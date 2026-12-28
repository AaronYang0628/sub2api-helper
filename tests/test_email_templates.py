import typing
import unittest

from helper.email_templates import BUILTIN_EMAIL_TEMPLATES, builtin_templates, resolve_template, set_builtin, template_color
from helper.schemas import Tone
from helper.store import TONES, Store


class EmailTemplateToneTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_the_schema_and_the_store_agree_on_the_palette_and_builtins_use_it(self):
        self.assertEqual(typing.get_args(Tone), TONES)
        self.assertTrue(all(item["color"] in TONES for item in BUILTIN_EMAIL_TEMPLATES))

    def test_template_colour_falls_back_to_gray(self):
        self.assertEqual([template_color(v) for v in ("red", "", None, "#fff", 3, "Red")], ["red", "gray", "gray", "gray", "gray", "gray"])

    def test_a_template_resolves_to_its_server_side_colour_and_label(self):
        saved = self.store.create("email_templates", {"name": "续费提醒", "subject": "s", "body": "b", "color": "blue"})
        plain = self.store.create("email_templates", {"name": "旧", "subject": "s", "body": "b"})
        self.assertEqual(resolve_template(self.store, str(saved["id"])), ("blue", "已发模板邮件「续费提醒」"))
        self.assertEqual(resolve_template(self.store, str(plain["id"])), ("gray", "已发模板邮件「旧」"))
        self.assertEqual(resolve_template(self.store, "builtin:inactive"), ("yellow", "已发模板邮件「长期未使用提醒」"))

    def test_builtin_overrides_are_independent_by_site_and_id_and_can_be_reset(self):
        site, other = "https://a.test", "https://b.test"
        defaults = builtin_templates(self.store, site)
        self.assertEqual(defaults, list(BUILTIN_EMAIL_TEMPLATES))
        inactive, maintenance = [t["id"] for t in defaults]
        value = {"name": "重新登录", "subject": "你好 {username}", "body": "邮箱 {email}", "color": "blue"}
        saved = set_builtin(self.store, site + "/", inactive, value)
        self.assertEqual(saved, dict(value, id=inactive, builtin=True))
        self.assertEqual(builtin_templates(self.store, site), [saved, defaults[1]])
        self.assertEqual(resolve_template(self.store, inactive, site), ("blue", "已发模板邮件「重新登录」"))
        self.assertEqual(builtin_templates(self.store, other), defaults)
        self.assertEqual(resolve_template(self.store, inactive, other)[0], "yellow")
        second = set_builtin(self.store, site, maintenance, value | {"name": "维护"})
        set_builtin(self.store, other, inactive, value)
        self.assertEqual(set_builtin(self.store, site, inactive, None), defaults[0])
        self.assertEqual(builtin_templates(self.store, site), [defaults[0], second])
        self.assertEqual(builtin_templates(self.store, other), [saved, defaults[1]])
        self.assertEqual(self.store.list("email_templates"), [])
        self.assertIsNone(set_builtin(self.store, site, "builtin:unknown", value))
        self.assertIsNone(set_builtin(self.store, site, "1", None))

    def test_free_form_deleted_and_garbage_ids_resolve_to_no_tint(self):
        saved = self.store.create("email_templates", {"name": "x", "subject": "s", "body": "b", "color": "red"})
        self.store.delete("email_templates", saved["id"])
        for value in (None, "", str(saved["id"]), "builtin:nope", "template:5", "1.5", 7, "9" * 40):
            with self.subTest(value=value):
                self.assertEqual(resolve_template(self.store, value), (None, ""))


if __name__ == "__main__":
    unittest.main()
