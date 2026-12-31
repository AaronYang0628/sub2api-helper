"""Resolve SMTP at delivery time; only a read-only status snapshot may be cached."""

import asyncio
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
import ipaddress
import re
import smtplib
import ssl
from time import monotonic
from unicodedata import category


PROBLEM_TEXT = {
    "not_configured": "尚未配置 SMTP（sub2api 与 Helper 均未设置）",
    "settings_unavailable": "暂时无法读取 sub2api 的设置，邮件暂不可用",
    "incomplete": "sub2api 的 SMTP 设置不完整（缺少发件人或端口无效）",
    "password_missing": "尚未在 Helper 填写 SMTP 密码",
    "secret_mismatch": "SMTP 密码与 sub2api 当前的 SMTP 账号不匹配，请重新填写",
    "vault_unavailable": "加密凭据不可用，请恢复数据卷中的密钥文件",
    "auth_failed": "SMTP 账号或密码不正确",
    "connection_failed": "无法连接 SMTP 服务器或 TLS 握手失败",
}


class MailConfigurationError(RuntimeError):
    def __init__(self, problem, source=None):
        self.problem = problem
        self.problem_text = PROBLEM_TEXT[problem]
        self.source = source
        super().__init__(self.problem_text)


class MailDeliveryError(RuntimeError):
    def __init__(self, retryable=False):
        super().__init__("SMTP delivery failed" if retryable else "SMTP delivery outcome is uncertain; review before resending")
        self.retryable = retryable


class MailNotSent(MailDeliveryError):
    def __init__(self, problem=None):
        super().__init__(retryable=True)
        self.problem = problem


SEND_FAILED = "SMTP 发送失败，请检查配置；未更改用户状态"


# What the gateway itself reports for a setting that was never touched.
SMTP_DEFAULTS = {"smtp_host": "", "smtp_username": "", "smtp_from_email": "", "smtp_from_name": "", "smtp_port": 587, "smtp_use_tls": False}


def valid_test_recipient(recipient):
    if not isinstance(recipient, str) or not 1 <= len(recipient) <= 254 or not recipient.isprintable():
        return False
    try:
        address = Address(addr_spec=recipient)
        if not address.username or not address.domain or address.addr_spec != recipient:
            return False
        # A single RFC 5322 header address can still have an invalid SMTP destination.
        domain = address.domain
        if domain.startswith("[") and domain.endswith("]"):
            literal = domain[1:-1]
            if literal.lower().startswith("ipv6:"):
                return "%" not in literal and bool(ipaddress.IPv6Address(literal[5:]))
            return bool(ipaddress.IPv4Address(literal))
        host = domain.encode("idna").decode("ascii")
        return len(host) <= 253 and all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                                        for label in host.split("."))
    except (ValueError, IndexError, HeaderParseError):
        return False


def _project(settings):
    if not isinstance(settings, dict):
        raise MailConfigurationError("settings_unavailable")
    # An older gateway may not know a field at all: that is its zero value, the same as unset.
    # A field that is present with the wrong type is an unreadable answer.
    values = {key: settings.get(key, default) for key, default in SMTP_DEFAULTS.items()}
    host, user, sender, name = (values[k] for k in ("smtp_host", "smtp_username", "smtp_from_email", "smtp_from_name"))
    port, use_tls = values["smtp_port"], values["smtp_use_tls"]
    if (not all(isinstance(s, str) for s in (host, user, sender, name))
            or type(port) is not int or type(use_tls) is not bool
            or len(host) > 253 or any(c.isspace() or category(c) == "Cc" for c in host)
            or any(category(c) == "Cc" for c in user + sender) or "\r" in name or "\n" in name):
        raise MailConfigurationError("settings_unavailable")
    if not host and not sender:
        raise MailConfigurationError("not_configured")
    if not host or not sender or not 1 <= port <= 65535:
        raise MailConfigurationError("incomplete", "upstream")
    try:
        # parseaddr alone accepts lists (on older Python) and some malformed addresses.
        header = EmailMessage()
        header["From"] = sender
        parsed = header["From"]
        address = parseaddr(sender)[1]
        if (parsed.defects or len(parsed.addresses) != 1 or not parsed.addresses[0].domain
                or not parsed.addresses[0].username or parsed.addresses[0].addr_spec != address):
            raise ValueError
        if name:
            formataddr((name, address))  # Verify the projected From is representable.
    except (ValueError, IndexError, UnicodeError):
        raise MailConfigurationError("settings_unavailable") from None
    return {"host": host, "port": port, "username": user, "from_email": address, "from_name": name,
            "tls": "ssl" if use_tls and port == 465 else "starttls"}


class Mailer:
    def __init__(self, config, upstream=None, vault=None):
        self.config = config
        self.upstream = upstream
        self.vault = vault
        self._status_cache = None
        self._status_version = 0

    def invalidate_status(self):
        # A read already in flight describes the settings that existed before this call.
        self._status_version += 1
        self._status_cache = None

    async def upstream_smtp(self):
        if self.upstream is None:
            raise MailConfigurationError("not_configured")
        try:
            settings = await self.upstream.settings()
        except Exception:
            raise MailConfigurationError("settings_unavailable") from None
        try:
            return _project(settings)
        except MailConfigurationError:
            raise
        except Exception:
            raise MailConfigurationError("settings_unavailable") from None

    async def _resolve(self):
        try:
            live = await self.upstream_smtp()
        except MailConfigurationError as exc:
            if exc.problem != "not_configured":
                raise
            cfg = self.config
            if not cfg.smtp_host or not cfg.smtp_from_addr:
                raise
            return {"source": "legacy", "host": cfg.smtp_host, "port": cfg.smtp_port, "username": cfg.smtp_user,
                    "password": cfg.smtp_password, "from_email": cfg.smtp_from_addr, "from_name": "", "tls": cfg.smtp_tls}

        password = ""
        if live["username"]:
            try:
                secret = self.vault.read_smtp()
                if secret is not None:
                    host, username, password = (secret[k] for k in ("host", "username", "password"))
            except Exception:
                raise MailConfigurationError("vault_unavailable", "upstream") from None
            if secret is None:
                raise MailConfigurationError("password_missing", "upstream")
            if host != live["host"] or username != live["username"]:
                raise MailConfigurationError("secret_mismatch", "upstream")
        return live | {"source": "upstream", "password": password}

    async def status(self):
        version = self._status_version
        if self._status_cache and monotonic() < self._status_cache[0]:
            return self._status_cache[1].copy()
        try:
            source, problem = (await self._resolve())["source"], None
        except MailConfigurationError as exc:
            source, problem = exc.source, exc.problem
        except Exception:
            source, problem = None, "settings_unavailable"
        result = {"configured": problem is None, "source": source, "problem": problem, "problem_text": PROBLEM_TEXT.get(problem)}
        if version == self._status_version:
            self._status_cache = monotonic() + 30, result
        return result.copy()

    async def test(self):
        problem = None
        try:
            cfg = await self._resolve()
            await asyncio.to_thread(self._deliver, cfg, None)
        except (MailConfigurationError, MailNotSent) as exc:
            problem = exc.problem
        return {"ok": problem is None, "problem": problem, "problem_text": PROBLEM_TEXT.get(problem)}

    async def send(self, to, subject, body):
        try:
            cfg = await self._resolve()
        except MailConfigurationError as exc:
            raise MailNotSent(exc.problem) from None
        if any(c in to + subject for c in "\r\n") or not parseaddr(to)[1]:
            raise ValueError("Invalid recipient or subject")
        message = EmailMessage()
        message["From"] = formataddr((cfg["from_name"], cfg["from_email"])) if cfg["from_name"] else cfg["from_email"]
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
        await asyncio.to_thread(self._deliver, cfg, message)

    @staticmethod
    def _deliver(cfg, message):
        data_started = accepted = False
        try:
            context = ssl.create_default_context()
            implicit = cfg["tls"] == "ssl"
            if implicit:
                connection = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=30, context=context)
            else:
                connection = smtplib.SMTP(cfg["host"], cfg["port"], timeout=30)
            with connection as smtp:
                if not implicit:
                    smtp.ehlo()
                    smtp.starttls(context=context)  # Raises if STARTTLS is not offered.
                    smtp.ehlo()
                if cfg["username"]:
                    smtp.login(cfg["username"], cfg["password"])
                if message is None:
                    accepted = True  # The login succeeded; the QUIT reply below says nothing about it.
                    return
                # Only the 354 reply to DATA permits smtplib to transmit the body.
                # Even losing the connection while waiting for 354 is safe to retry.
                getreply = smtp.getreply

                def delivery_reply():
                    nonlocal data_started
                    reply = getreply()
                    if reply[0] == 354:
                        data_started = True
                    return reply

                smtp.getreply = delivery_reply
                try:
                    rejected = smtp.send_message(message)
                    if rejected:
                        raise smtplib.SMTPRecipientsRefused(rejected)
                finally:
                    smtp.getreply = getreply
                accepted = True  # The server replied 2xx to DATA; QUIT cannot change that outcome.
        except Exception as exc:
            if accepted:
                # Only the teardown failed (for example a QUIT timeout after the final 2xx).
                return
            if not data_started:
                problem = "auth_failed" if isinstance(exc, smtplib.SMTPAuthenticationError) else "connection_failed"
                raise MailNotSent(problem) from None
            retryable = isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError))
            raise MailDeliveryError(retryable) from None
