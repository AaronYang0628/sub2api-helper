"""Built-in email templates and the row tint a template-based send carries.

A template names one of a fixed set of tones; the colour is looked up here on the server from the
template the administrator picked, so a browser can never choose what tint a row gets.
"""

from .store import TONES

BUILTIN_EMAIL_TEMPLATES = (
    {
        "id": "builtin:inactive",
        "name": "长期未使用提醒",
        "subject": "账户长期未使用提醒",
        "body": "您好 {username}，您的账户近期未使用（最近使用：{last_used_at}），请及时登录查看。如有疑问请联系管理员。",
        "builtin": True,
        "color": "yellow",
    },
    {
        "id": "builtin:maintenance",
        "name": "服务维护通知",
        "subject": "服务维护通知",
        "body": "您好 {username}，服务将进行维护，请留意管理员后续通知。",
        "builtin": True,
        "color": "gray",
    },
)


def template_color(value):
    return value if value in TONES else "gray"


def resolve_template(store, template_id):
    """``(tone, label)`` for the template a manual mail was composed from, ``(None, "")`` for free-form mail.

    An id that no longer exists (a template deleted while the dialog was open) is treated as free-form:
    the mail itself must still go out.
    """
    if not isinstance(template_id, str) or not template_id:
        return None, ""
    for item in BUILTIN_EMAIL_TEMPLATES:
        if item["id"] == template_id:
            return template_color(item["color"]), f"已发模板邮件「{item['name']}」"
    # Ids are positive SQLite integers; anything else (or an absurdly long number) simply names no template.
    if not template_id.isascii() or not template_id.isdigit() or len(template_id) > 18:
        return None, ""
    saved = store.get("email_templates", int(template_id))
    if not saved:
        return None, ""
    return template_color(saved.get("color")), f"已发模板邮件「{str(saved.get('name') or '')[:80]}」"
