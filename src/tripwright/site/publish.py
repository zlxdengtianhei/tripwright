"""Publish committed, scanned trip pages to one Git repository (no GitHub API or token).

A trip gets a public page only when the user said yes (the user, 2026-12-12: 默认不部署，由 Agent 问并告知风险).
The answer lives in the trip's `share.yaml`: `publish: true` publishes and keeps the page up to date, `publish: false`
leaves it (a page already online stays as it was), `off: true` removes it. The user gives it in the conversation:
the agent records a `share_page` setting with the user's words (on, no or off), and the next publish writes it into
`share.yaml`, so it lasts with the trip. A trip with a `path` from before and no `publish` keeps its page as it is,
without updates, until the user answers. Without an answer nothing is published.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

from tripwright.remote.config import RemoteConfig
from tripwright.repo.git import Git, GitError

from .share import ShareBlocked, scan_tree, share_site

AUTHOR = {"GIT_AUTHOR_NAME": "tripwright", "GIT_AUTHOR_EMAIL": "share@tripwright.invalid",
          "GIT_COMMITTER_NAME": "tripwright", "GIT_COMMITTER_EMAIL": "share@tripwright.invalid"}
NOTICE_KEY = "share-blocked"
_PUBLISH_LOCK_TIMEOUT = 120
PATH = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?$")
SETTING = "share_page"
# the user's answer, as the setting's value says it → what it writes into share.yaml
CHOICES = {"on": dict(publish=True), "yes": dict(publish=True), "true": dict(publish=True), "publish": dict(publish=True),
           "no": dict(publish=False), "false": dict(publish=False), "keep": dict(publish=False),
           "off": dict(publish=False, off=True), "remove": dict(publish=False, off=True)}
log = logging.getLogger("tripwright.share")


class PublishError(RuntimeError):
    pass


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(scratch, 0o600)
    os.replace(scratch, path)


def run(command: list[str], *, cwd: Path | None = None, env: dict | None = None) -> str:
    try:
        done = subprocess.run(command, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True, timeout=45)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PublishError(f"{command[0]} could not finish: {type(error).__name__}") from None
    if done.returncode:
        # Git can echo an SSH URL containing credentials; do not copy its stderr into logs or records.
        log.debug("share git command failed with status %s", done.returncode)
        raise PublishError(f"git {command[1] if len(command) > 1 else ''} failed; check the public repository and its write access")
    return done.stdout.strip()


def connection_file(data_dir) -> Path:
    return Path(data_dir) / "share.json"


def share_connection(data_dir) -> dict | None:
    value = read_json(connection_file(data_dir))
    return value if isinstance(value.get("repo_url"), str) and isinstance(value.get("branch"), str) else None


def pages_url(repo_url: str) -> str | None:
    found = re.search(r"(?:ssh\.)?github\.com(?::443)?[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", repo_url)
    if not found:
        return None
    owner, repo = found.groups()
    return f"https://{owner}.github.io/{'' if repo == owner + '.github.io' else repo + '/'}"


def _git_environment(data_dir: Path, repo_url: str) -> dict:
    if Path(repo_url).is_absolute():
        return {}
    from tripwright.remote.tenants import ssh_command

    config = RemoteConfig(public_url="http://localhost", data_dir=data_dir, repo_url=repo_url,
                          ssh_key=data_dir / "share/ssh/deploy_key", known_hosts=data_dir / "share/ssh/known_hosts")
    return {"GIT_SSH_COMMAND": ssh_command(config)}


def _roots(data_dir) -> tuple[Path, Path]:
    root = Path(data_dir) / "share"
    return root / "public", root / "build"


_ROOT_INDEX = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
    '<meta name="robots" content="noindex,nofollow"><meta name="referrer" content="no-referrer"><title>TripWright Shared Pages</title>'
    '<style>body{font:16px/1.6 system-ui,sans-serif;max-width:38rem;margin:14vh auto;padding:0 1.25rem;color:#1b2430;background:#f4f5f3}'
    'main{background:#fff;border:1px solid #c3cdd4;border-radius:4px;padding:1.5rem}h1{font-size:1.25rem;margin:0 0 .5rem}p{margin:.5rem 0;color:#55606b}</style></head>'
    '<body><main><h1>TripWright Shared Trip Pages</h1><p>Open a trip using the full shared subpath link provided by the trip owner.</p>'
    '<p lang="zh-CN">请通过行程分享者提供的完整子路径链接打开行程页。本根目录不列出任何行程目录。</p></main></body></html>\n'
)


def _root_files(clone: Path):
    for path in clone.iterdir():
        if path.is_file() and path.name not in ("robots.txt", ".nojekyll", "index.html"):
            path.unlink()
    (clone / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    (clone / ".nojekyll").write_text("", encoding="utf-8")
    (clone / "index.html").write_text(_ROOT_INDEX, encoding="utf-8")


def _commit(clone: Path, message: str, now: datetime) -> str | None:
    run(["git", "add", "-A"], cwd=clone)
    if not run(["git", "status", "--porcelain"], cwd=clone):
        return None
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
    run(["git", "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", message], cwd=clone,
        env=AUTHOR | {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})
    return run(["git", "rev-parse", "HEAD"], cwd=clone)


def connect(data_dir, repo_url: str, branch: str = "main", *, environ=os.environ, fetch_keys=None) -> str:
    """Verify a real minimal push before saving share.json; no service restart is needed."""
    from tripwright.remote.connection import repo_key
    from tripwright.remote.envconfig import resolved, ssh_files

    data_dir = Path(data_dir)
    repo_key(data_dir / "share")
    repo_url = resolved(repo_url, environ)
    if not Path(repo_url).is_absolute():
        ssh_files(data_dir / "share/ssh", repo_url, environ, fetch_keys)
    env = _git_environment(data_dir, repo_url)
    clone, _ = _roots(data_dir)
    stage = clone.with_name(".connect-public")
    shutil.rmtree(stage, ignore_errors=True)
    stage.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        run(["git", "clone", "--quiet", "--", repo_url, str(stage)], env=env)
        run(["git", "symbolic-ref", "HEAD", f"refs/heads/{branch}"], cwd=stage)
        _root_files(stage)
        _commit(stage, "Initialize tripwright public pages", datetime.now(timezone.utc))
        run(["git", "push", "--quiet", "origin", f"HEAD:{branch}"], cwd=stage, env=env)
    except (PublishError, GitError, OSError) as error:
        shutil.rmtree(stage, ignore_errors=True)
        raise PublishError(f"Public repository connection failed; nothing was saved: {error}") from None
    with _publish_lock(data_dir):
        old = clone.with_name(".old-public")
        shutil.rmtree(old, ignore_errors=True)
        if clone.exists():
            clone.rename(old)
        stage.rename(clone)
        shutil.rmtree(old, ignore_errors=True)
    write_json(connection_file(data_dir), dict(repo_url=repo_url, branch=branch, pages_url=pages_url(repo_url)))
    base = pages_url(repo_url) or "<public-pages-base>/"
    return (f"Connected on {branch}. Public pages: {base}<path>/. A trip publishes only after the user says yes: the agent "
            f"asks once, after a plan is saved, and says what goes public; publish: true in trips/<trip>/share.yaml does "
            f"the same, off: true removes a page.")


@contextmanager
def _publish_lock(data_dir):
    """One cross-process lock from the public-path commit to the push: the service's background publisher and a
    `share connect` in another process take turns instead of racing on the same public clone and trip repository."""
    try:
        import fcntl
    except ImportError:  # a platform without flock publishes without the lock rather than failing
        yield
        return
    folder = Path(data_dir) / "share"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(folder / "publish.lock", "a+")
    deadline = time.monotonic() + _PUBLISH_LOCK_TIMEOUT
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() >= deadline:
                handle.close()
                raise PublishError(f"Another publish has held the public repository for {_PUBLISH_LOCK_TIMEOUT:g} seconds; "
                                   "try again later") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


def _clone(data_dir: Path, connection: dict) -> Path:
    clone, _ = _roots(data_dir)
    env = _git_environment(data_dir, connection["repo_url"])
    if not (clone / ".git").is_dir() or Git(clone).remote_url("origin") != connection["repo_url"]:
        shutil.rmtree(clone, ignore_errors=True)
        clone.parent.mkdir(parents=True, exist_ok=True)
        run(["git", "clone", "--quiet", "--branch", connection["branch"], "--", connection["repo_url"], str(clone)], env=env)
    run(["git", "fetch", "--quiet", "origin", connection["branch"]], cwd=clone, env=env)
    run(["git", "checkout", "--quiet", "-B", connection["branch"], f"origin/{connection['branch']}"], cwd=clone)
    run(["git", "reset", "--quiet", "--hard", f"origin/{connection['branch']}"], cwd=clone)
    return clone


def _settings(repository, trip: str, rev: str) -> dict:
    from tripwright.repo import index, layout

    files = repository.committed(rev, f"{layout.trip_folder(trip)}/share.yaml")
    text = files.get(f"{layout.trip_folder(trip)}/share.yaml")
    value = layout.parse("share.yaml", text) if text is not None else {}
    if not isinstance(value, dict):
        raise PublishError("share.yaml must be a mapping")
    if False in value:  # YAML 1.1 reads the documented, unquoted key `off` as boolean False
        value["off"] = value.pop(False)
    if "publish" in value and not isinstance(value["publish"], bool):
        value["publish"] = str(value["publish"]).strip().casefold() in ("true", "yes", "on", "1")
    path = value.get("path")
    if path is not None and (not isinstance(path, str) or not PATH.fullmatch(path)):
        raise PublishError("share.yaml path must be a lowercase URL path segment (letters, digits and '-')")
    return value


def _default_path(repository, trip: str, rev: str, settings: dict, committer) -> tuple[str, dict]:
    """The random name is committed in the trip repository, never only on the service volume."""
    return _write_settings(repository, trip, dict(settings, path=_random_path(trip)), committer, "tripwright: choose public page path")


def _random_path(trip: str) -> str:
    return re.sub(r"^\d{4}-\d{2}-", "", trip).lower() + "-" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(2))


def _write_settings(repository, trip: str, settings: dict, committer, message: str) -> tuple[str, dict]:
    """Commit (and push) the trip's share.yaml; the committed revision and the settings."""
    from tripwright.repo import layout

    relative = f"{layout.trip_folder(trip)}/share.yaml"
    lock = committer.lock if committer is not None else nullcontext()
    with lock:
        target = repository.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(layout.dump(settings), encoding="utf-8")
        when = datetime.now(timezone.utc).isoformat(timespec="seconds")
        revision = repository.git.commit(message, add=[relative], remove=[], when=when)
        if repository.remote():
            outcome = repository.git.push(repository.remote(), repository.branch)
            if outcome != "ok":
                raise PublishError("The private trip repository did not accept the public page settings; nothing was published")
            repository.git.fetch(repository.remote(), repository.branch)
        if committer is not None:
            # Giving another trip a public path must not switch the service's active index.
            active = (committer.head_record() or {}).get("trip", trip)
            committer.set_head(revision, trip=active)
    return revision, settings


def answer(store, owner: str, *, at: str | None = None) -> dict | None:
    """The user's newest answer to "publish this trip?" for the current trip: the `share_page` setting the user's own
    message set (an agent's inference never publishes), as `{id, choice}` with choice a CHOICES value, else None."""
    from tripwright import consider
    from tripwright.storage import now

    at = at or now()
    found = [item for item in consider.settings(store, owner, at=at) if item["key"] == SETTING and consider.said_by_user(store, owner, item)]
    chosen = consider.best(found, SETTING)
    if chosen is None:
        return None
    choice = consider.share_choice_of(chosen)
    return dict(id=chosen["id"], choice=choice) if choice is not None else None


def uncounted(store, owner: str) -> list[dict]:
    """The share_page answers recorded for the current trip that do not count, each with why and how to record it
    again (consider.setting_not_in_effect), so `share connect` names them instead of only "waiting for the user's yes"
    (a real host, 2026-12-16: a yes recorded without the turn's speaker)."""
    from tripwright import consider
    from tripwright.storage import now

    at = now()
    return [found for item in consider.settings(store, owner, at=at) if item["key"] == SETTING
            for found in [consider.setting_not_in_effect(store, owner, item, at=at, language="en")] if found]


def decided(settings: dict) -> bool:
    """Whether share.yaml holds the user's answer (publish or off)."""
    return "publish" in settings or bool(settings.get("off"))


def choice(repository, trip: str, rev: str = "HEAD") -> dict:
    """The committed share.yaml of a trip, `{}` when there is none (for the service's question)."""
    return _settings(repository, trip, rev)


def _answered(repository, store, owner: str, trip: str, rev: str, settings: dict, previous: dict, committer,
              *, remote_edit: bool = False) -> tuple[str, dict]:
    """Write the user's newest answer into share.yaml once (the setting's id is kept on the record, so an answer is
    written once and a later hand edit of share.yaml stands); a yes also picks the random path."""
    given = answer(store, owner)
    if given is None or previous.get("answer") == given["id"]:
        return rev, settings
    # A synced hand edit (including deletion) stands over any older unanswered
    # ledger choice, whether yes or no/off, on a service that has never
    # processed that answer.
    if remote_edit:
        _record(store, owner, trip, answer=given["id"])
        return rev, settings
    wanted = dict(settings, **given["choice"])
    if not wanted.get("off"):
        wanted.pop("off", None)
    if wanted.get("publish") and not wanted.get("path"):
        wanted["path"] = _random_path(trip)
    if wanted != settings:
        rev, settings = _write_settings(repository, trip, wanted, committer, "tripwright: record the user's public page choice")
    _record(store, owner, trip, answer=given["id"])  # after the write: an answer the repository refused is tried again
    return rev, settings


def _page_url(connection: dict, path: str) -> str:
    base = (connection.get("pages_url") or "").rstrip("/") + "/" if connection.get("pages_url") else None
    return f"{base}{path}/" if base else path


def _current_trip(repository, rev: str) -> str | None:
    from tripwright.repo import index

    try:
        return index.config_of(repository.committed(rev, "tripwright.yaml")).get("current_trip")
    except ValueError:
        return None


def _record(store, owner: str, trip: str, **changes) -> dict:
    from tripwright.storage import now

    try:
        record = store.get("share", owner, trip)
    except ValueError:
        record = dict(id=trip, trip=trip)
    if "status" in changes and changes["status"] != "published":
        record.pop("subpages", None)
    record.update(changes, at=now())
    store.put("share", owner, record)
    if changes.get("ok") and trip != "unknown":
        try:
            stale = store.get("share", owner, "unknown")
            stale.update(ok=True, status="superseded", error=None, replaced_by=trip, at=now())
            store.put("share", owner, stale)
        except ValueError:
            pass
    return record


def _failure_trip(store, owner: str, trip: str | None) -> str:
    if trip:
        return trip
    plans = [item.get("plan") for item in store.all("versions", owner)]
    return next((value["id"] for value in reversed(plans) if value and value.get("id")), "unknown")


def _reason(error: Exception) -> str:
    if isinstance(error, PublishError):
        return str(error)[-300:]  # PublishError messages are constructed without connector strings or found values
    text = str(error).casefold()
    if "current trip" in text or "committed plan" in text:
        return "trip_unavailable"
    if "share.yaml" in text:
        return "settings_invalid"
    if isinstance(error, (GitError, OSError)):
        return "connection_or_filesystem_failed"
    return type(error).__name__


def publish(repo_root, *, trip: str | None = None, rev: str = "HEAD", data_dir=None, store=None, owner: str = "local",
            committer=None, now: datetime | None = None) -> dict:
    """Read one committed version → build/scan → replace only its subdirectory → commit/push."""
    from tripwright.repo import layout
    from tripwright.repo.workspace import Repository
    from tripwright.site.share import load_trip

    repository = Repository(repo_root, owner=owner)
    data_dir = Path(data_dir) if data_dir is not None else __import__("tripwright.remote.connection", fromlist=["data_directory"]).data_directory()
    asked_for = trip
    own_store = store is None
    store = store or __import__("tripwright.storage", fromlist=["Store"]).Store(repository.state_path)
    clock = now or datetime.now(timezone.utc)
    connection = share_connection(data_dir)
    try:
        plan, people = load_trip(repo_root, trip=trip, rev=rev)
        trip = plan["id"]
        # the version this revision carries: its own, or the newest before it (a publish after the user's yes runs at a
        # commit that recorded only that answer)
        version = next(((entry["trailers"].get("Tripwright-Version") or [None])[-1] for entry in repository.git.log(rev)
                        if entry["trailers"].get("Tripwright-Version")), None)
        if connection is None:
            raise PublishError("No public repository: run tripwright share key and share connect")
        with _publish_lock(data_dir):
            # the settings as they stand now (the newest commit), the plan as the version being published has it: a
            # yes or a path written after that version was committed still counts
            settings = _settings(repository, trip, "HEAD")
            if settings.get("repository"):
                return _record(store, owner, trip, ok=False, status="separate_repository", plan_version=version,
                               error="A per-trip repository needs another deployment or manual publication; nothing was pushed")
            previous = _record(store, owner, trip)
            # The store holds the committer's active trip even when another writer's tripwright.yaml names another;
            # only a standalone republish (no committer) follows the committed current_trip.
            active_trip = (committer.head_record() or {}).get("trip") if committer is not None else None
            active_trip = active_trip or _current_trip(repository, rev)
            current = (asked_for is None and committer is None) or trip == active_trip
            if current:
                # the answer in the ledger is the current trip's: written into share.yaml once, where it lasts
                rev, settings = _answered(repository, store, owner, trip, rev, settings, previous, committer,
                                          remote_edit=asked_for is not None and committer is not None)
            if not settings.get("off") and settings.get("publish") is not True:
                # no yes from the user: nothing is pushed; a page from before (its path) stays online as it was
                kept = settings.get("path")
                status = "kept" if kept else "declined" if settings.get("publish") is False else "unconfirmed"
                outcome = _record(store, owner, trip, ok=True, plan_version=version, changed=False, blocked=None, error=None,
                                  status=status, url=_page_url(connection, kept) if kept else None, path=kept or None)
                missed = uncounted(store, owner) if status == "unconfirmed" and current else []  # the ledger is the current trip's
                return dict(outcome, uncounted=missed) if missed else outcome
            if not settings.get("path") and not settings.get("off"):
                rev, settings = _default_path(repository, trip, rev, settings, committer)
            path = settings.get("path") or previous.get("path")
            if not path:
                return _record(store, owner, trip, ok=True, status="off", plan_version=version, changed=False)
            old = previous.get("path")
            clone = _clone(data_dir, connection)
            _root_files(clone)
            changed = False
            skipped_links = None
            subpages = []
            url = _page_url(connection, path)
            if not settings.get("off"):
                from tripwright.genui.bridge import _live_records, _load_canvases

                _, build = _roots(data_dir)
                site_base = connection.get("pages_url") or pages_url(connection["repo_url"])
                share_pending = [
                    check for check in (store.all("pending_checks", owner) if current else [])
                    if check.get("status") == "open" and (check.get("resolver") is not None or check.get("urgency") is not None)
                ]
                extras = dict(intro=settings.get("intro"), route=settings.get("route"),
                              changes=settings.get("changes"), extra_links=settings.get("extra_links"),
                              pages_url=site_base)
                canvases = [rec for rec in _live_records(_load_canvases(store, owner))
                            if rec.get("trip_id") == trip and rec.get("status") == "active" and rec.get("public_share")]
                if canvases:
                    extras["canvases"] = canvases
                    if settings.get("log"):
                        extras["log"] = settings["log"]
                    for rec in canvases:
                        href = f"{rec['slug']}.html"
                        subpages.append(dict(slug=rec["slug"], kind=rec["kind"], title=rec["title"], href=href,
                                             url=f"{url.rstrip('/')}/{href}", published=True,
                                             nav_mounted=bool(rec.get("pin_nav", True)), spec_hash=rec["spec_hash"]))
                built = share_site(plan, build / trip, people=people, english=settings.get("english"),
                                   extras=extras,
                                   pending_checks=share_pending or None,
                                   theme=settings.get("theme"), now=clock, redact=bool(settings.get("redact")))
                skipped_links = built["skipped_links"] or None
                for name in {old, path} - {None}:
                    shutil.rmtree(clone / name, ignore_errors=True)
                shutil.copytree(built["out"], clone / path)
                findings = scan_tree(clone / path, built["rules"].zh)
                if findings:
                    raise ShareBlocked(findings)
            else:
                for name in {old, path} - {None}:
                    shutil.rmtree(clone / name, ignore_errors=True)
            commit = _commit(clone, "Update public trip page", clock)
            if commit:
                run(["git", "push", "--quiet", "origin", f"HEAD:{connection['branch']}"], cwd=clone,
                    env=_git_environment(data_dir, connection["repo_url"]))
                changed = True
        # The notice first, then the record: whoever reads the record (a test polling it, a visitor's next turn) then
        # sees the notice that goes with it, never the one from the version before (CI 43153221577, 2026-11-12).
        notice(store, owner, None)
        return _record(store, owner, trip, ok=True, status="off" if settings.get("off") else "published",
                       url=None if settings.get("off") else url, path=path, plan_version=version, revision=rev,
                       public_commit=commit, changed=changed, blocked=None, error=None, skipped_links=skipped_links,
                       subpages=subpages)
    except ShareBlocked as blocked:
        notice(store, owner, blocked.findings)
        _record(store, owner, _failure_trip(store, owner, trip), ok=False, status="blocked",
                plan_version=locals().get("version"), blocked=blocked.findings, error=None)
        raise
    except Exception as error:
        _record(store, owner, _failure_trip(store, owner, trip), ok=False, status="error",
                plan_version=locals().get("version"), error=_reason(error))
        raise PublishError(_reason(error)) from None
    finally:
        if own_store:
            store.close()


def republish(repo_root, *, data_dir=None, owner: str = "local", store=None) -> list[dict]:
    """`share connect`'s catch-up: every trip with a committed plan and the user's yes publishes once at its current head;
    the others are listed as they are (unconfirmed, declined, kept, off).

    One entry per trip for the command to print; blocked findings stay categories and file counts, never values.
    """
    from tripwright.remote.connection import trips
    from tripwright.repo import layout
    from tripwright.repo.workspace import Repository
    from tripwright.storage import Store

    repository = Repository(repo_root, owner=owner)
    own_store = store is None
    store = store or Store(repository.state_path)
    try:
        results = []
        for trip in trips(repository.git):
            if f"{layout.trip_folder(trip)}/plan/places.yaml" not in repository.committed("HEAD", f"{layout.trip_folder(trip)}/plan"):
                results.append(dict(trip=trip, status="no_plan"))
                continue
            try:
                outcome = publish(repo_root, trip=trip, data_dir=data_dir, store=store, owner=owner)
                entry = dict(trip=trip, status=outcome["status"], url=outcome.get("url"))
                if outcome.get("uncounted"):
                    entry["uncounted"] = outcome["uncounted"]
                if outcome.get("skipped_links"):
                    entry["skipped_links"] = outcome["skipped_links"]
                if not outcome["ok"]:
                    entry["reason"] = outcome.get("error") or outcome["status"]
            except ShareBlocked as blocked:
                entry = dict(trip=trip, status="blocked", categories=sorted(blocked.findings),
                             files=len({page for pages in blocked.findings.values() for page in pages}))
            except PublishError as error:
                entry = dict(trip=trip, status="error", reason=str(error))
            results.append(entry)
        return results
    finally:
        if own_store:
            store.close()


class Publisher:
    """One coalescing worker per committer; failures stay out of the request and committer threads."""
    def __init__(self, committer, quiet: float = 20.0):
        self.committer, self.quiet = committer, quiet
        self.data_dir = __import__("tripwright.remote.connection", fromlist=["data_directory"]).data_directory()
        self.revision = None
        self._pending: dict[str | None, str] = {}
        self._lock = threading.Lock()
        self.pending_answer = False  # the user answered whether the trip gets a page: publish after the next commit
        self.wakeup = threading.Event()
        self.stopping = threading.Event()
        self.thread = None

    def schedule(self, revision: str, *, trip: str | None = None):
        if share_connection(self.data_dir) is None:
            return
        with self._lock:
            if self.stopping.is_set():
                return
            self.revision = self._pending[trip] = revision
            self.wakeup.set()
            if self.thread is None or not self.thread.is_alive():
                self.thread = threading.Thread(target=self._work, name="tripwright-share", daemon=True)
                self.thread.start()

    def answered(self):
        """The user answered "publish this trip?" in a turn: the commit that records it schedules a publish."""
        self.pending_answer = True

    def take_answer(self) -> bool:
        pending, self.pending_answer = self.pending_answer, False
        return pending

    def _work(self):
        while not self.stopping.is_set():
            self.wakeup.wait()
            while self.wakeup.is_set():
                self.wakeup.clear()
                if self.stopping.is_set():
                    return
                self.wakeup.wait(self.quiet)
            with self._lock:
                if self.stopping.is_set() or self.wakeup.is_set():
                    continue
                batch, self._pending = self._pending, {}
                self.revision = None
            # Apply explicit remote edits before any ordinary plan publish for the same trip.
            if None in batch:
                batch[None] = batch.pop(None)
            for trip, revision in batch.items():
                try:
                    publish(self.committer.repo.root, trip=trip, rev=revision, data_dir=self.data_dir,
                            store=self.committer.store, owner=self.committer.owner, committer=self.committer)
                except Exception as error:
                    safe = str(error)[-300:] if isinstance(error, (PublishError, ShareBlocked)) else type(error).__name__
                    log.warning("public page was not published: %s", safe)

    def stop(self):
        self.stopping.set()
        self.wakeup.set()
        if self.thread:
            self.thread.join(timeout=2)


def notice(store, owner: str, findings: dict[str, list[str]] | None):
    """Keep one open notice while the page is blocked; categories and pages only, never values."""
    from tripwright.repo import notices
    from tripwright.storage import identifier, now

    notices.close(store, owner, key=NOTICE_KEY)
    if not findings:
        return None
    categories = ", ".join(findings)
    where = "; ".join(f"{key}: {', '.join(pages)}" for key, pages in findings.items())
    record = dict(id=identifier("N"), notice_id=None, kind="share_blocked", key=NOTICE_KEY, created_at=now(),
                  user_line=f"分享页这一版没有发布：扫描发现 {categories}；网上还是上一版。",
                  detail=f"Share page not published: the privacy scan found {categories} (pages: {where}). Values are not shown. "
                         "Reword those parts of the plan; the next committed version retries.", paths=sorted({p for ps in findings.values() for p in ps}),
                  once=False, status="open")
    record["notice_id"] = record["id"]
    store.put("notices", owner, record, insert=True)
    return record
