"""A mail server on this computer. It takes emails only over TLS from someone who signed in, and keeps them."""
from __future__ import annotations

import base64
import datetime
import ipaddress
import re
import socketserver
import ssl
import threading
import time
from contextlib import contextmanager
from email import message_from_bytes, policy
from email.message import EmailMessage

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

USERNAME, PASSWORD, SENDER = "site", "a made-up password", "TripWright <code@mail.example.org>"


def certificate(directory) -> tuple[str, str]:
    """The files of a certificate for localhost, and of its key. Whoever sets SSL_CERT_FILE to the first one trusts it."""
    key, name, now = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]), datetime.datetime.now(datetime.UTC)
    signed = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(key, hashes.SHA256()))
    files = directory / "mail-cert.pem", directory / "mail-key.pem"
    files[0].write_bytes(signed.public_bytes(serialization.Encoding.PEM))
    files[1].write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(files[0]), str(files[1])


class FakeMailServer:
    def __init__(self, cert: tuple[str, str], *, tls_from_the_start: bool = False) -> None:
        self.inbox: list[EmailMessage] = []
        self.answers: dict[str, str] = {}  # to a command, instead of agreeing; "hang up" ends the connection
        self.offers_tls = True
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._tls.load_cert_chain(*cert)
        self._from_the_start = tls_from_the_start

    @contextmanager
    def running(self, port: int = 0):
        fake = self

        class Talk(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    fake._talk(self.request)
                except (OSError, EOFError):
                    pass

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = daemon_threads = True

        with Server(("127.0.0.1", port), Talk) as server:
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
            try:
                yield server.server_address[1]
            finally:
                server.shutdown()

    def _talk(self, sock) -> None:
        if self._from_the_start:
            sock = self._tls.wrap_socket(sock, server_side=True)
        secure, signed_in, lines = self._from_the_start, False, sock.makefile("rb")

        def say(line: str) -> None:
            sock.sendall(line.encode() + b"\r\n")

        say("220 localhost")
        while line := lines.readline():
            words = line.decode().strip()
            command = words.split()[0].upper()
            if command in self.answers:
                if self.answers[command] == "hang up":
                    return sock.close()
                say(self.answers[command])
            elif command == "EHLO":
                say("250-localhost\r\n250 " + ("AUTH PLAIN" if secure else "STARTTLS" if self.offers_tls else "HELP"))
            elif command == "STARTTLS":
                say("220 go on")
                sock = self._tls.wrap_socket(sock, server_side=True)
                secure, lines = True, sock.makefile("rb")
            elif command == "AUTH":
                assert secure, "a password came in plain text"
                signed_in = base64.b64decode(words.split()[2]).decode().split("\0")[1:] == [USERNAME, PASSWORD]
                say("235 yes" if signed_in else "535 no")
            elif command in ("MAIL", "RCPT"):
                say("250 ok" if signed_in else "530 sign in first")
            elif command == "DATA":
                say("354 go on")
                data = b""
                while (part := lines.readline()) != b".\r\n":
                    data += part.removeprefix(b".") if part.startswith(b"..") else part
                if self.answers.get("sent") == "hang up":
                    return sock.close()
                self.inbox.append(message_from_bytes(data, policy=policy.default))
                say("250 taken")
            elif command == "QUIT":
                return say("221 bye")
            else:
                say("250 ok")

    def last_to(self, address: str) -> EmailMessage:
        return [email for email in self.inbox if email["To"] == address.strip().lower()][-1]

    def code_for(self, address: str) -> str:
        return re.match(r"\d{6}", self.last_to(address)["Subject"])[0]

    def install(self, monkeypatch, port: int, cert: tuple[str, str]) -> None:
        for name, value in {"SMTP_HOST": "localhost", "SMTP_PORT": str(port), "SMTP_USERNAME": USERNAME, "SMTP_PASSWORD": PASSWORD,
                            "EMAIL_FROM": SENDER}.items():
            monkeypatch.setenv(f"TRIPWRIGHT_{name}", value)
        monkeypatch.setenv("SSL_CERT_FILE", cert[0])
        monkeypatch.setattr("tripwright.platform.mail.domain_exists", lambda domain: not domain.endswith(".con"))


def main() -> None:
    """``python mail_fakes.py <directory> <port>``: keep running, and write every email into the directory."""
    import pathlib
    import sys

    directory = pathlib.Path(sys.argv[1])
    cert = certificate(directory)
    server, written = FakeMailServer(cert), 0
    with server.running(int(sys.argv[2])):
        while True:
            for email in server.inbox[written:]:
                written += 1
                (directory / f"{written:03d}.eml").write_bytes(email.as_bytes())
            time.sleep(0.1)


if __name__ == "__main__":
    main()
