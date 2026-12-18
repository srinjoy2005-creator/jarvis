"""Email over IMAP/SMTP with an app password (Gmail, Yahoo, iCloud, Zoho, most providers).

Reading never marks mail as read. Sending always asks you first (see tools.py).
The password is kept in Windows Credential Manager when available.
"""
from __future__ import annotations

import email
import email.header
import email.utils
import imaplib
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from html.parser import HTMLParser

log = logging.getLogger("jarvis.mail")
KEYRING_SERVICE = "jarvis-hub-mail"

PRESETS = {
    "gmail.com": ("imap.gmail.com", 993, "smtp.gmail.com", 465),
    "googlemail.com": ("imap.gmail.com", 993, "smtp.gmail.com", 465),
    "yahoo.com": ("imap.mail.yahoo.com", 993, "smtp.mail.yahoo.com", 465),
    "icloud.com": ("imap.mail.me.com", 993, "smtp.mail.me.com", 587),
    "me.com": ("imap.mail.me.com", 993, "smtp.mail.me.com", 587),
    "zoho.com": ("imap.zoho.com", 993, "smtp.zoho.com", 465),
    "zohomail.in": ("imap.zoho.in", 993, "smtp.zoho.in", 465),
    "rediffmail.com": ("imap.rediffmail.com", 993, "smtp.rediffmail.com", 465),
}


def preset_for(address: str):
    return PRESETS.get(address.split("@")[-1].lower().strip())


def save_password(address: str, password: str, db) -> str:
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, address, password)
        db.put("mail_password", None)
        return "credential-manager"
    except Exception:
        db.put("mail_password", password)  # local fallback (runtime/jarvis.db)
        return "local"


def load_password(address: str, db) -> str:
    try:
        import keyring
        pw = keyring.get_password(KEYRING_SERVICE, address)
        if pw:
            return pw
    except Exception:
        pass
    return db.get("mail_password") or ""


def _dec(v) -> str:
    if not v:
        return ""
    parts = []
    for text, enc in email.header.decode_header(v):
        parts.append(text.decode(enc or "utf-8", "replace") if isinstance(text, bytes) else text)
    return "".join(parts).strip()


class _Strip(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag in ("br", "p", "div", "li", "tr"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, d):
        if not self.skip:
            self.out.append(d)


def body_text(msg: email.message.Message, limit: int = 4000) -> str:
    plain, html = "", ""
    for part in msg.walk() if msg.is_multipart() else [msg]:
        ctype = part.get_content_type()
        if part.get_content_disposition() == "attachment":
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", "replace")
        except Exception:
            continue
        if ctype == "text/plain" and not plain:
            plain = text
        elif ctype == "text/html" and not html:
            html = text
    if not plain and html:
        p = _Strip()
        p.feed(html)
        plain = "".join(p.out)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", plain)).strip()[:limit]


class Mail:
    def __init__(self, hub):
        self.hub = hub

    def cfg(self) -> dict:
        return self.hub.db.settings()["mail"]

    def configured(self) -> bool:
        c = self.cfg()
        return bool(c.get("enabled") and c.get("address") and c.get("imap_host"))

    def _imap(self) -> imaplib.IMAP4_SSL:
        c = self.cfg()
        m = imaplib.IMAP4_SSL(c["imap_host"], int(c.get("imap_port") or 993), timeout=30)
        m.login(c["address"], load_password(c["address"], self.hub.db))
        return m

    def test(self) -> str:
        m = self._imap()
        try:
            m.select("INBOX", readonly=True)
            return "Connected."
        finally:
            m.logout()

    def fetch_new(self, last_uid: int, limit: int = 25) -> tuple[list[dict], int]:
        """Unread messages newer than last_uid (headers + a text snippet)."""
        m = self._imap()
        out, top = [], last_uid
        try:
            m.select("INBOX", readonly=True)
            typ, data = m.uid("search", None, "UNSEEN", f"UID {last_uid + 1}:*")
            uids = [int(u) for u in (data[0] or b"").split() if int(u) > last_uid][-limit:]
            for uid in uids:
                typ, parts = m.uid("fetch", str(uid), "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if not raw:
                    continue
                msg = email.message_from_bytes(raw)
                name, addr = email.utils.parseaddr(_dec(msg.get("From")))
                try:
                    ts = email.utils.parsedate_to_datetime(msg.get("Date")).timestamp()
                except Exception:
                    import time
                    ts = time.time()
                out.append({"uid": uid, "from": name or addr, "address": addr, "subject": _dec(msg.get("Subject")),
                            "text": body_text(msg, 1500), "ts": ts, "message_id": msg.get("Message-ID", "")})
                top = max(top, uid)
        finally:
            try:
                m.logout()
            except Exception:
                pass
        return out, top

    def latest_uid(self) -> int:
        m = self._imap()
        try:
            m.select("INBOX", readonly=True)
            typ, data = m.uid("search", None, "ALL")
            ids = (data[0] or b"").split()
            return int(ids[-1]) if ids else 0
        finally:
            m.logout()

    def read(self, uid: int) -> dict:
        m = self._imap()
        try:
            m.select("INBOX", readonly=True)
            typ, parts = m.uid("fetch", str(uid), "(BODY.PEEK[])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
            if not raw:
                raise ValueError("Message not found")
            msg = email.message_from_bytes(raw)
            return {"from": _dec(msg.get("From")), "to": _dec(msg.get("To")), "subject": _dec(msg.get("Subject")),
                    "date": msg.get("Date", ""), "text": body_text(msg), "message_id": msg.get("Message-ID", ""),
                    "reply_to": _dec(msg.get("Reply-To")) or _dec(msg.get("From"))}
        finally:
            m.logout()

    def search(self, query: str, limit: int = 10) -> list[dict]:
        m = self._imap()
        out = []
        try:
            m.select("INBOX", readonly=True)
            q = query.replace('"', "")
            typ, data = m.uid("search", "CHARSET", "UTF-8", "OR", "SUBJECT", f'"{q}"', "FROM", f'"{q}"')
            for uid in (data[0] or b"").split()[-limit:][::-1]:
                typ, parts = m.uid("fetch", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
                h = email.message_from_bytes(raw)
                out.append({"uid": int(uid), "from": _dec(h.get("From")), "subject": _dec(h.get("Subject")),
                            "date": h.get("Date", "")})
        finally:
            m.logout()
        return out

    def send(self, to: str, subject: str, body: str, in_reply_to: str = "") -> str:
        c = self.cfg()
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = c["address"], to, subject
        if in_reply_to:
            msg["In-Reply-To"] = msg["References"] = in_reply_to
        msg.set_content(body)
        host, port = c.get("smtp_host"), int(c.get("smtp_port") or 465)
        pw = load_password(c["address"], self.hub.db)
        ctx = ssl.create_default_context()
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
                s.login(c["address"], pw)
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as s:
                s.starttls(context=ctx)
                s.login(c["address"], pw)
                s.send_message(msg)
        return f"Sent to {to}."
