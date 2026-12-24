"""Minimal local fake IMAP server over SSL for tests. Not a real mailbox."""

from __future__ import annotations

import socket
import ssl
import threading
from pathlib import Path


class FakeMailbox:
    def __init__(self) -> None:
        self.uidvalidity = "1000"
        self.messages: dict[int, bytes] = {}
        self.flags: dict[int, set] = {}
        self.commands: list[str] = []
        self.unreadable: set[int] = set()  # UIDs whose FETCH returns no body (simulated read failure)
        self.username = "buyer-box@example.com"
        self.password = "fake-imap-auth-code"

    def add(self, uid: int, raw: bytes) -> None:
        self.messages[uid] = raw
        self.flags.setdefault(uid, set())


class FakeIMAPServer:
    def __init__(self, certfile: Path, keyfile: Path, mailbox: FakeMailbox) -> None:
        self.mailbox = mailbox
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(str(certfile), str(keyfile))
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop = True
        try:
            socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
        except OSError:
            pass
        self.sock.close()

    def _serve(self) -> None:
        while not self._stop:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            if self._stop:
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        try:
            conn = self.ctx.wrap_socket(client, server_side=True)
        except (ssl.SSLError, OSError):
            return
        f = conn.makefile("rwb")
        mb = self.mailbox
        try:
            f.write(b"* OK fake IMAP ready\r\n")
            f.flush()
            while True:
                line = f.readline()
                if not line:
                    return
                text = line.decode("utf-8", "replace").strip()
                parts = text.split(" ")
                if len(parts) < 2:
                    continue
                tag, cmd = parts[0], parts[1].upper()
                rest = parts[2:]
                mb.commands.append(text if cmd != "LOGIN" else tag + " LOGIN <redacted>")
                if cmd == "CAPABILITY":
                    f.write(b"* CAPABILITY IMAP4rev1\r\n" + tag.encode() + b" OK done\r\n")
                elif cmd == "LOGIN":
                    user = rest[0].strip('"') if rest else ""
                    pw = rest[1].strip('"') if len(rest) > 1 else ""
                    if user == mb.username and pw == mb.password:
                        f.write(tag.encode() + b" OK LOGIN completed\r\n")
                    else:
                        f.write(tag.encode() + b" NO LOGIN failed\r\n")
                elif cmd in ("SELECT", "EXAMINE"):
                    mode = "READ-ONLY" if cmd == "EXAMINE" else "READ-WRITE"
                    f.write(("* " + str(len(mb.messages)) + " EXISTS\r\n* OK [UIDVALIDITY " + mb.uidvalidity
                             + "] ok\r\n* OK [UIDNEXT " + str(max(mb.messages or {0: 0}) + 1) + "] ok\r\n").encode())
                    f.write(tag.encode() + (" OK [READ-ONLY] EXAMINE completed\r\n" if cmd == "EXAMINE"
                                            else " OK [READ-WRITE] SELECT completed\r\n").encode())
                elif cmd == "UID" and rest and rest[0].upper() == "SEARCH":
                    start = 1
                    if len(rest) > 1 and rest[1].upper() == "SINCE":
                        uids = sorted(mb.messages)
                        f.write(("* SEARCH " + " ".join(str(u) for u in uids) + "\r\n").encode())
                        f.write(tag.encode() + b" OK SEARCH completed\r\n")
                        f.flush()
                        continue
                    for tok in rest[1:]:
                        if tok.upper().startswith("UID"):
                            rng = tok[3:] if len(tok) > 3 else (rest[rest.index(tok) + 1] if rest.index(tok) + 1 < len(rest) else "")
                            try:
                                start = int(rng.split(":")[0])
                            except ValueError:
                                start = 1
                    uid_set = None
                    for tok in rest[1:]:
                        if tok.upper().startswith("UID"):
                            rng = tok[3:] if len(tok) > 3 else (rest[rest.index(tok) + 1] if rest.index(tok) + 1 < len(rest) else "")
                            if "," in rng or (":" in rng and not rng.endswith(":*")):
                                uid_set = set()
                                for part in rng.split(","):
                                    if ":" in part:
                                        a, b = part.split(":", 1)
                                        uid_set.update(range(int(a), int(b) + 1))
                                    elif part.isdigit():
                                        uid_set.add(int(part))
                    if uid_set is not None:
                        uids = sorted(u for u in mb.messages if u in uid_set)
                    else:
                        uids = sorted(u for u in mb.messages if u >= start)
                    f.write(("* SEARCH " + " ".join(str(u) for u in uids) + "\r\n").encode())
                    f.write(tag.encode() + b" OK SEARCH completed\r\n")
                elif cmd == "UID" and rest and rest[0].upper() == "FETCH":
                    uid = int(rest[1])
                    raw = None if uid in mb.unreadable else mb.messages.get(uid)
                    if raw is None:
                        f.write(tag.encode() + b" OK FETCH completed\r\n")
                    else:
                        seq = sorted(mb.messages).index(uid) + 1
                        flags = " ".join(sorted(mb.flags.get(uid, set())))
                        f.write((str(seq) and ("* " + str(seq) + " FETCH (UID " + str(uid) + " FLAGS (" + flags
                                              + ") BODY[] {" + str(len(raw)) + "}\r\n")).encode())
                        f.write(raw + b")\r\n")
                        f.write(tag.encode() + b" OK FETCH completed\r\n")
                elif cmd == "LOGOUT":
                    f.write(b"* BYE\r\n" + tag.encode() + b" OK LOGOUT\r\n")
                    f.flush()
                    return
                else:
                    f.write(tag.encode() + b" BAD unknown\r\n")
                f.flush()
        except (OSError, ssl.SSLError, ValueError):
            return
        finally:
            try:
                conn.close()
            except OSError:
                pass
