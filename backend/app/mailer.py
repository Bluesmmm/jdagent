"""Mail the board sends: only 邮箱登录 codes for now. Plain SMTP, so any provider works (Alibaba Cloud DirectMail,
Tencent Exmail, Resend's SMTP, ...): SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASSWORD / MAIL_FROM."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

from .config import Settings


class MailError(Exception):
    pass


def mail_ready(settings: Settings) -> bool:
    return bool(settings.smtp_host and settings.smtp_user and settings.smtp_password and settings.mail_from)


def _sender(settings: Settings) -> str:
    name, addr = parseaddr(settings.mail_from or "")
    return formataddr((name or "专属求职助手", addr or settings.smtp_user or ""))


def send_mail(settings: Settings, to: str, subject: str, text: str, html: str | None = None) -> None:
    if not mail_ready(settings):
        raise MailError("没有配置发信")
    msg = EmailMessage()
    msg["From"] = _sender(settings)
    msg["To"] = to
    msg["Subject"] = subject
    domain = (parseaddr(settings.mail_from or "")[1] or "localhost").split("@")[-1]
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=20,
                                  context=ssl.create_default_context()) as smtp:
                smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                smtp.login(settings.smtp_user, settings.smtp_password)
                smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"{type(exc).__name__}: {exc}"[:200]) from exc


def code_mail(code: str) -> tuple[str, str, str]:
    """(subject, text, html) of a sign-in code."""
    subject = f"登录验证码 {code}"
    text = (f"你的登录验证码是 {code}，10 分钟内有效。\n\n"
            "如果不是你本人在登录，忽略这封邮件就好，没有验证码别人登录不了。")
    html = f"""<div style="font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;color:#141413;max-width:420px">
<p style="font-size:15px">你的登录验证码是</p>
<p style="font-size:32px;font-weight:700;letter-spacing:6px;margin:8px 0 16px">{code}</p>
<p style="font-size:13px;color:#75736b">10 分钟内有效。如果不是你本人在登录，忽略这封邮件就好。</p>
</div>"""
    return subject, text, html
