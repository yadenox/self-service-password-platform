import re
import ssl
import threading
from socketserver import StreamRequestHandler, TCPServer

from tests.lab.openldap import LISTEN


class MailHandler(StreamRequestHandler):
    def reply(self, line):
        self.wfile.write(line + b"\r\n")

    def handle(self):
        self.reply(b"220 localhost ESMTP")
        sender = None
        recipients = []
        for line in self.rfile:
            command = line.rstrip(b"\r\n")
            upper = command.upper()
            address = re.fullmatch(rb"(MAIL FROM|RCPT TO):<([^>]+)>", command, re.IGNORECASE)
            if upper.startswith((b"EHLO ", b"HELO ")):
                self.reply(b"250-localhost\r\n250 8BITMIME")
            elif address and address[1].upper() == b"MAIL FROM":
                sender = address[2].decode("ascii")
                recipients = []
                self.reply(b"250 Sender accepted")
            elif address and address[1].upper() == b"RCPT TO" and sender is not None:
                recipients.append(address[2].decode("ascii"))
                self.reply(b"250 Recipient accepted")
            elif upper == b"DATA" and recipients:
                self.reply(b"354 End with <CRLF>.<CRLF>")
                if not self.receive_message(sender, recipients):
                    return
                sender = None
                recipients = []
                self.reply(b"250 Queued in lab mailbox")
            elif upper == b"QUIT":
                self.reply(b"221 Closing connection")
                return
            else:
                self.reply(b"500 Unexpected command")

    def receive_message(self, sender, recipients):
        lines = []
        for line in self.rfile:
            if line == b".\r\n":
                self.server.store_message(sender, recipients, b"".join(lines))
                return True
            lines.append(line[1:] if line.startswith(b"..") else line)
        return False


class LoopbackSMTP(TCPServer):
    def __init__(self, lab):
        self.mailbox = lab.path / "smtp-mailbox"
        self.mailbox.mkdir()
        self.envelopes = []
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(lab.path / "server.pem", lab.path / "server.key")
        super().__init__((LISTEN, 0), MailHandler)
        self.port = self.server_address[1]

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        try:
            return self.tls.wrap_socket(connection, server_side=True), address
        except OSError:
            connection.close()
            raise

    def store_message(self, sender, recipients, message):
        path = self.mailbox / f"{len(self.envelopes):04}.eml"
        path.write_bytes(message)
        self.envelopes.append((sender, tuple(recipients)))

    def start(self):
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.shutdown()
        self.server_close()
        self.thread.join(timeout=5)
