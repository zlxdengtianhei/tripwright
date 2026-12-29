"""Run an isolated TripWright Cloud instance with python -m tripwright.platform.cloud_server."""
from __future__ import annotations

import os
import re
import secrets
import stat
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

import uvicorn
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse
from starlette.routing import Route

from tripwright.guidance import GuidanceRouter, load_pack
from tripwright.platform.allowance import Allowance, FreeUse
from tripwright.platform.auth import OAuthConfig, SQLiteIdentityStore, UnifiedAuthService
from tripwright.platform.copy_bridge import CopyBridge
from tripwright.platform.copy_bridge_store import open_copy_bridge_store
from tripwright.platform.email_codes import EmailCodes, EmailLimits
from tripwright.platform.email_login import EmailSignIn
from tripwright.platform.guides.library import Guides
from tripwright.platform.guides.store import MB, GuideStore, Limits
from tripwright.platform.hosting import CloudHostingConfig, ShortLinkRegistry, create_cloud_app
from tripwright.platform.https_only import HttpsOnlyMiddleware
from tripwright.platform.mail import SmtpMailer
from tripwright.platform.model_router import (
    AnthropicMessagesProvider,
    ModelRouter,
    SpendLedger,
    SqliteSpendBackend,
    VertexAIProvider,
)
from tripwright.platform.identity_providers import GitHubProvider, GoogleProvider, OAuthProvider, is_loopback_origin
from tripwright.platform.oauth_grants import OAuthGrantStore
from tripwright.platform.oauth_login import OAuthLoginService
from tripwright.platform.planner.places import PlaceBook, PlaceFinder
from tripwright.platform.planner.planner import TripPlanner
from tripwright.platform.planner.store import RunStore
from tripwright.platform.server_log import write_kinds_and_places_only
from tripwright.platform.site_gate import SitePasscodeGateMiddleware, read_site_passcode
from tripwright.platform.staging_seed import OWNER, TRIP_ID, seed_staging
from tripwright.platform.telegram import TelegramBot
from tripwright.platform.trip_index import CloudTripIndex
from tripwright.platform.trip_workspace import CloudTripWorkspace
from tripwright.platform.usage import UsageLog
from tripwright.platform.valkey_limiter import create_rate_limiter
from tripwright.platform.wechat import WeChatMiniProgram
from tripwright.platform.workspace_preview import load_workspace_preview
from tripwright.ports.storage import open_store
from tripwright.providers.photon import PhotonProvider
from tripwright.remote.config import RemoteConfig
from tripwright.remote.tenants import provider_mode, served_router


def read_secret_env(name: str) -> str | None:
    path = os.getenv(name + "_FILE")
    if path:
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise ValueError(f"Cannot read {name}_FILE") from None
        if not value:
            raise ValueError(f"Empty {name}_FILE")
        return value
    return os.getenv(name, "").strip() or None


def _persistent_secret(directory: Path, name: str) -> str:
    supplied = read_secret_env("TRIPWRIGHT_" + name.upper())
    if supplied:
        return supplied
    destination = directory / name
    if not destination.exists():
        # Publish a complete file exclusively, including during simultaneous starts.
        with NamedTemporaryFile(dir=directory, mode="w") as stream:
            stream.write(secrets.token_hex(32))
            stream.flush()
            try:
                os.link(stream.name, destination)
            except FileExistsError:
                pass
    with os.fdopen(os.open(destination, os.O_RDONLY | os.O_NOFOLLOW), "r") as stream:
        mode = os.fstat(stream.fileno()).st_mode
        if not stat.S_ISREG(mode) or stat.S_IMODE(mode) != 0o600:
            raise ValueError(f"Expected a regular 0600 {name} file")
        token = stream.read().strip()
    if not token:
        raise ValueError(f"Empty {name} file")
    return token


def _pair(id_name: str, secret_name: str) -> tuple[str, str] | None:
    """The id and secret of one registered app, or None when neither is set."""
    app_id, secret = read_secret_env(id_name), read_secret_env(secret_name)
    if bool(app_id) != bool(secret):
        raise ValueError(f"Set both {id_name} and {secret_name}(_FILE), or neither")
    return (app_id, secret) if app_id and secret else None


def read_identity_providers() -> list[OAuthProvider]:
    """Offer only the sign-ins this server has credentials for."""
    offered = (("TRIPWRIGHT_GITHUB", GitHubProvider), ("TRIPWRIGHT_GOOGLE", GoogleProvider))
    pairs = [(provider, _pair(prefix + "_CLIENT_ID", prefix + "_CLIENT_SECRET")) for prefix, provider in offered]
    return [provider(*pair) for provider, pair in pairs if pair]


def _count(name: str, default: int) -> int:
    value = os.getenv(f"TRIPWRIGHT_{name}", "").strip() or str(default)
    if not value.isdecimal() or int(value) < 1:
        raise ValueError(f"TRIPWRIGHT_{name}: write a whole number above 0")
    return int(value)


def read_mailer() -> tuple[SmtpMailer, EmailLimits] | None:
    """What sends the codes for signing in by email, and how many. Without TRIPWRIGHT_SMTP_HOST the site offers no such sign-in."""
    host = read_secret_env("TRIPWRIGHT_SMTP_HOST")
    if not host:
        return None
    given = {name: read_secret_env(f"TRIPWRIGHT_{name}") for name in ("SMTP_USERNAME", "SMTP_PASSWORD", "EMAIL_FROM")}
    if missing := [f"TRIPWRIGHT_{name}" for name, value in given.items() if not value]:
        raise ValueError(f"TRIPWRIGHT_SMTP_HOST is set, so also set {', '.join(missing)} (or name a file: append _FILE)")
    mailer = SmtpMailer(host, _count("SMTP_PORT", 587), given["SMTP_USERNAME"], given["SMTP_PASSWORD"], given["EMAIL_FROM"])
    return mailer, EmailLimits(address_hour=_count("EMAIL_ADDRESS_HOUR", EmailLimits.address_hour),
                          network_hour=_count("EMAIL_NETWORK_HOUR", EmailLimits.network_hour), site_day=_count("EMAIL_SITE_DAY", EmailLimits.site_day))


def _accounts(name: str) -> frozenset[str] | None:
    listed = os.getenv(f"TRIPWRIGHT_{name}")
    if listed is None:
        return None
    accounts = frozenset(re.split(r"[\s,]+", listed.strip())) - {""}
    if not all(re.fullmatch(r"[a-z_]+:\S+", one) for one in accounts):  # which one is not said: this line goes to the log
        raise ValueError(f"TRIPWRIGHT_{name}: write each account as provider:id, for example github:1234567")
    return accounts


def read_app_accounts() -> frozenset[str] | None:
    """Who may connect an AI app. Not set: every account. Set and empty: nobody, so an emptied line never opens the door."""
    return _accounts("AI_APP_ACCOUNTS")


def read_free_use() -> FreeUse:
    """What the site does for free for one account, one browser and one network, and which accounts it does not limit."""
    legacy_plans = os.getenv("TRIPWRIGHT_FREE_PLANS")
    legacy_changes = os.getenv("TRIPWRIGHT_FREE_CHANGES")
    fallback = int(legacy_changes) if legacy_changes and legacy_changes.strip().isdigit() else (
        int(legacy_plans) if legacy_plans and legacy_plans.strip().isdigit() else FreeUse.total)
    return FreeUse(total=_count("FREE_TOTAL", fallback),
                   browser=_count("FREE_PLANS_BROWSER", FreeUse.browser), network=_count("FREE_PLANS_NETWORK", FreeUse.network),
                   unlimited=_accounts("UNLIMITED_ACCOUNTS") or frozenset())


def read_guide_limits() -> Limits:
    """What one file, one trip, one account and the whole site may hold. An unset line keeps its default."""
    asked = {"file": "FILE_MB", "unpacked": "UNPACKED_MB", "trip_pages": "TRIP_PAGES", "account": "ACCOUNT_MB", "site": "SITE_MB"}
    given = {field: int(value) for field, name in asked.items() if (value := (os.getenv(f"TRIPWRIGHT_GUIDE_{name}") or "").strip())}
    return Limits(**{field: value if field == "trip_pages" else value * MB for field, value in given.items()})


def _port():
    return int(os.getenv("TRIPWRIGHT_PORT") or os.getenv("PORT") or "18787")


def build_staging_app_from_env():
    workspace = os.getenv("TRIPWRIGHT_WORKSPACE_TRIP_DIR")
    gate_file = os.getenv("TRIPWRIGHT_SITE_PASSCODE_FILE")
    passcode = read_site_passcode(Path(gate_file)) if gate_file else os.getenv("TRIPWRIGHT_SITE_PASSCODE")
    local = (os.getenv("TRIPWRIGHT_ALLOW_UNPROTECTED_LOCAL") == "1"
             and os.getenv("TRIPWRIGHT_HOST") in ("127.0.0.1", "::1"))
    if workspace and not (passcode or "").strip() and not local:
        raise ValueError("TRIPWRIGHT_SITE_PASSCODE_FILE is required when serving a workspace trip")
    directory = Path(os.getenv("TRIPWRIGHT_DATA_DIR", "~/.tripwright-cloud")).expanduser().resolve()
    if workspace and directory.is_relative_to(Path(workspace).resolve()):
        raise ValueError("Workspace and cloud storage must be separate")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    unified_workspace = os.getenv("TRIPWRIGHT_UNIFIED_WORKSPACE") == "1"
    enable_local_test_auth = os.getenv("TRIPWRIGHT_ENABLE_LOCAL_TEST_AUTH") == "1"
    host_bind = os.getenv("TRIPWRIGHT_HOST", "127.0.0.1")
    origin = os.getenv("TRIPWRIGHT_PUBLIC_ORIGIN") or f"http://127.0.0.1:{_port()}"
    origin = RemoteConfig(public_url=origin, data_dir=directory).public_url
    if enable_local_test_auth and (host_bind not in ("127.0.0.1", "::1", "localhost") or not is_loopback_origin(origin)):
        raise ValueError("TRIPWRIGHT_ENABLE_LOCAL_TEST_AUTH is only permitted on loopback host and origin")
    bot_token = read_secret_env("TRIPWRIGHT_TG_BOT_TOKEN")
    wechat_app = _pair("TRIPWRIGHT_WECHAT_APP_ID", "TRIPWRIGHT_WECHAT_APP_SECRET")
    cfg = CloudHostingConfig(oauth=OAuthConfig(issuer=origin, resource_url=origin + "/mcp", app_accounts=read_app_accounts()),
                             admin_token=_persistent_secret(directory, "admin_token"),
                             telegram=TelegramBot(bot_token) if bot_token else None,
                             wechat=WeChatMiniProgram(*wechat_app) if wechat_app else None,
                             contact_email=(os.getenv("TRIPWRIGHT_CONTACT_EMAIL") or "").strip() or None)
    db = read_secret_env("TRIPWRIGHT_DATABASE_URL")
    if db and not db.startswith(("postgres://", "postgresql://")):
        raise ValueError("Expected a PostgreSQL database URL")
    if db and unified_workspace:
        raise ValueError(
            "TRIPWRIGHT_DATABASE_URL cannot be used with TRIPWRIGHT_UNIFIED_WORKSPACE=1 yet: accounts and the list of who "
            "owns which trip are files in TRIPWRIGHT_DATA_DIR, so a new instance would show people an empty account while "
            "their trips are still in the database. Unset TRIPWRIGHT_DATABASE_URL and put TRIPWRIGHT_DATA_DIR on a "
            "persistent disk: trips, accounts and ownership are then kept and backed up together (deploy/ACCOUNTS.md).")
    valkey = read_secret_env("TRIPWRIGHT_VALKEY_URL")
    key = read_secret_env("TRIPWRIGHT_ANTHROPIC_API_KEY")
    vertex = read_secret_env("TRIPWRIGHT_VERTEX_API_KEY") if unified_workspace else None
    models = guide_models = plan_models = spend = None
    daily_usd = float(os.getenv("TRIPWRIGHT_MODEL_DAILY_USD") or 2)
    account_usd = float(os.getenv("TRIPWRIGHT_MODEL_DAILY_USD_ACCOUNT") or daily_usd / 2)
    account_usd = min(account_usd, daily_usd)
    daily_asks = int(os.getenv("TRIPWRIGHT_MODEL_DAILY_ASKS") or 15)
    providers = read_identity_providers()
    mailer = read_mailer()
    seed = not workspace and not unified_workspace and os.getenv("TRIPWRIGHT_STAGING_SEED", "1") == "1"
    shell = os.getenv("TRIPWRIGHT_WEB_SHELL_DIST")
    registry = ShortLinkRegistry()

    with ExitStack() as initializing:
        try:
            store = open_store(db, prepare_threshold=None) if db else open_store(directory / "cloud.sqlite")
            initializing.callback(store.close)
            bridge_store = open_copy_bridge_store(db or directory / "cloud.sqlite", prepare_threshold=None)
            initializing.callback(bridge_store.close)
            bridge = CopyBridge(store=bridge_store)
            # Keep account mappings and merged guest revocations across JWT key reuse.
            identities = SQLiteIdentityStore(directory / "identities.sqlite")
            initializing.callback(identities.close)
            grants = OAuthGrantStore(directory / "identities.sqlite")
            initializing.callback(grants.close)
            signing_secret = _persistent_secret(directory, "signing_secret")
            auth = UnifiedAuthService(
                identities, oauth_config=cfg.oauth, token_secret=signing_secret, grants=grants,
            )
            limiter = create_rate_limiter(valkey or "")
            if hasattr(limiter, "close"):
                initializing.callback(limiter.close)
            catalog = seed_staging(store, registry, bridge) if seed else {}
            if key or unified_workspace:  # also without a key: a deleted account leaves the counts of earlier days too
                backend = SqliteSpendBackend(directory / "spend.sqlite")
                initializing.callback(backend.close)
                spend = SpendLedger(backend, site_daily_limit_usd=daily_usd, account_daily_limit_usd=account_usd,
                                    user_daily_asks=daily_asks, auth=auth,
                                    unlimited=_accounts("UNLIMITED_ACCOUNTS") or frozenset())
                # One vendor each, never a second one to fall back on: the pages name who reads what a traveler writes.
                if key:
                    models = ModelRouter({"claude_platform": AnthropicMessagesProvider(key)}, ledger=spend)
                elif vertex:
                    models = ModelRouter({"gcp_vertex": VertexAIProvider(vertex, access_token="")}, ledger=spend)
                if vertex and os.getenv("TRIPWRIGHT_GUIDES", "1") != "0":
                    guide_models = ModelRouter({"gcp_vertex": VertexAIProvider(vertex, access_token="")}, ledger=spend)
                if vertex and os.getenv("TRIPWRIGHT_PLANNER", "1") != "0":
                    plan_models = ModelRouter({"gcp_vertex": VertexAIProvider(vertex, access_token="")}, ledger=spend)
        except Exception:
            raise RuntimeError("Cloud storage initialization failed") from None

        preview = None
        if workspace:
            try:
                preview = load_workspace_preview(Path(workspace), store, registry, bridge)
            except Exception:
                # YAML and model validation errors may include verbatim private input.
                raise ValueError("Workspace preview failed validation") from None
            catalog = preview.catalog

        trip_ws = None
        oauth_login = None
        usage = None
        guides = None
        planner = place_finder = None
        if unified_workspace:
            trip_index = CloudTripIndex(directory / "trips_index.sqlite")
            initializing.callback(trip_index.close)
            trip_ws = CloudTripWorkspace(store, trip_index, query_router=served_router(store, directory))
            guide_store = GuideStore(directory)
            initializing.callback(guide_store.close)
            guides = Guides(guide_store, trip_ws, read_guide_limits())
            runs, places = RunStore(directory), PlaceBook(directory)
            initializing.callback(runs.close)
            initializing.callback(places.close)
            planner = TripPlanner(trip_ws, guides, Allowance(store, auth, read_free_use()), runs, places)
            place_finder = PlaceFinder(places, trip_ws.service.jobs.submit, trip_ws.service.query_router.geocode,
                                       PhotonProvider(timeout=10) if provider_mode() == "live" else None)
            usage = UsageLog(directory / "usage.sqlite")
            initializing.callback(usage.close)
            by_email = None
            if mailer is not None:
                codes = EmailCodes(directory / "identities.sqlite", auth.derive_key("email-codes/v1"), limits=mailer[1])
                initializing.callback(codes.close)
                by_email = EmailSignIn(codes, mailer[0])
            oauth_login = OAuthLoginService(
                auth,
                origin=origin,
                signing_secret=signing_secret,
                providers=providers,
                enable_local_test_auth=enable_local_test_auth,
                revocation_store=trip_index,
                usage=usage,
                by_email=by_email,
            )

        def summary(user_id, trip_id):
            if trip_ws is not None:
                return trip_ws.trip_summary_for(user_id, trip_id)
            if preview and trip_id == preview.trip_id:
                return preview.summary
            if seed and trip_id == TRIP_ID:
                snapshot = store.get("versions", OWNER, TRIP_ID)
                return dict(trip_id=trip_id, title=snapshot["title"],
                            constraints=[item["text"] for item in snapshot["items"]])
            return None

        app = create_cloud_app(
            cfg, auth=auth, registry=registry, bridge=bridge, storage_port=store, rate_limiter=limiter,
            guidance_router=GuidanceRouter(load_pack()), model_router=models, trip_summary_provider=summary,
            web_shell_dist=Path(shell) if shell else None, canvas_catalog=catalog, passcode_form=True,
            require_anonymous_proof=True,
            landing_html=preview.landing_html if preview else None,
            trip_meta=preview.trip_meta if preview else None,
            oauth_login=oauth_login,
            trip_workspace=trip_ws,
            require_login=bool(trip_ws is not None),
            usage=usage,
            spend=spend,
            guides=guides,
            guide_models=guide_models,
            planner=planner,
            plan_models=plan_models,
            place_finder=place_finder,
        )
        https = origin.lower().startswith("https://")
        if passcode is None:
            outer = app
            if https:
                app.add_middleware(HttpsOnlyMiddleware, public_origin=origin)
        else:
            outer = SitePasscodeGateMiddleware(app, passcode=passcode, signing_secret=signing_secret)
            if https:  # outside the gate, so the passcode is not typed into a plain page
                outer = HttpsOnlyMiddleware(outer, public_origin=origin)
        resources = initializing.pop_all()

    @asynccontextmanager
    async def lifespan(application):
        with resources:
            async with cloud_lifespan(application) as state:
                yield state

    async def health(request):
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    async def ready(request):
        try:
            await run_in_threadpool(store.owners, "versions")
            ok = (await run_in_threadpool(limiter.health))["ok"]
        except Exception:
            ok = False
        return JSONResponse({"ready": ok}, 200 if ok else 503, headers={"Cache-Control": "no-store"})

    cloud_lifespan = app.router.lifespan_context
    app.router.lifespan_context = lifespan
    app.routes.extend([Route("/healthz", health), Route("/readyz", ready)])
    return outer


def main():
    app = build_staging_app_from_env()
    write_kinds_and_places_only()
    uvicorn.run(app, host=os.getenv("TRIPWRIGHT_HOST", "127.0.0.1"),
                port=_port(), access_log=False, log_config=None,
                timeout_graceful_shutdown=5)  # an AI app may hold a listening request open for hours


if __name__ == "__main__":
    main()
