from __future__ import annotations

import json
import os
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests._helper_loader import REPO_ROOT, helper


ALLOWLIST_TOOL_PATH = REPO_ROOT / "tools" / "configure_allowlist.py"
ALLOWLIST_SPEC = importlib.util.spec_from_file_location(
    "grokbot_configure_allowlist", ALLOWLIST_TOOL_PATH
)
if ALLOWLIST_SPEC is None or ALLOWLIST_SPEC.loader is None:
    raise RuntimeError(f"could not load {ALLOWLIST_TOOL_PATH}")
configure_allowlist = importlib.util.module_from_spec(ALLOWLIST_SPEC)
ALLOWLIST_SPEC.loader.exec_module(configure_allowlist)


class ReadPolicyTests(unittest.TestCase):
    def test_empty_allowlist_environment_uses_bridge_default(self) -> None:
        with tempfile.TemporaryDirectory(prefix="grokbot-policy-path-test-") as td:
            bridge = Path(td) / "bridge"
            probe = """
import importlib.util
import sys
from pathlib import Path

path = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("policy_path_probe", path)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
print(module.ALLOWLIST_PATH)
"""
            env = os.environ.copy()
            env["IMESSAGE_BRIDGE_DIR"] = str(bridge)
            env["COWORK_IMESSAGE_BRIDGE_DIR"] = str(bridge)
            env["COWORK_IMESSAGE_READ_ALLOWLIST"] = ""
            result = subprocess.run(
                [sys.executable, "-c", probe, str(REPO_ROOT / "bin" / "helper.py")],
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(),
            str(Path(os.path.abspath(bridge)) / "contacts" / "allowed_chats.txt"),
        )

    def test_product_policy_environment_uses_policy_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="grokbot-policy-root-test-") as td:
            bridge = Path(td) / "bridge"
            policy = Path(td) / "policies" / "openai"
            probe = """
import importlib.util
import sys
from pathlib import Path

path = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("policy_root_probe", path)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
print(module.POLICY_ROOT)
print(module.READ_POLICY_PATH)
print(module.BLOCKLIST_PATH)
print(module.ALLOWLIST_PATH)
"""
            env = os.environ.copy()
            env["IMESSAGE_BRIDGE_DIR"] = str(bridge)
            env["IMESSAGE_POLICY_DIR"] = str(policy)
            env["COWORK_IMESSAGE_READ_ALLOWLIST"] = ""
            result = subprocess.run(
                [sys.executable, "-c", probe, str(REPO_ROOT / "bin" / "helper.py")],
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(),
            [
                str(Path(os.path.abspath(policy))),
                str(Path(os.path.abspath(policy)) / "read_policy.txt"),
                str(Path(os.path.abspath(policy)) / "blocked_chats.txt"),
                str(Path(os.path.abspath(policy)) / "allowed_chats.txt"),
            ],
        )

    def test_policy_loader_rejects_directory_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="grokbot-policy-dir-test-") as td:
            with mock.patch.object(helper, "log"):
                self.assertEqual(helper._load_list(Path(td)), ())

    def test_allowlist_defaults_to_deny_and_blocklist_takes_precedence(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist",
            allowlist=("+14155551234", "friend@example.com"),
            blocklist=("friend@example.com",),
        )
        messages = [
            {"chat_id": "+14155551234", "sender": "+14155551234"},
            {"chat_id": "friend@example.com", "sender": "friend@example.com"},
            {"chat_id": "+14155559876", "sender": "+14155559876"},
        ]

        filtered = helper.apply_read_policy(messages, policy)

        self.assertEqual(filtered, messages[:1])

    def test_allowlisted_sender_does_not_open_unlisted_group_chat(self) -> None:
        policy = helper.PrivacyPolicy(mode="allowlist", allowlist=("+15551234567",), blocklist=())
        self.assertTrue(helper.is_read_allowed("+15551234567", "+15551234567", policy))
        self.assertFalse(helper.is_read_allowed("chat123456789", "+15551234567", policy))
        self.assertFalse(helper.is_read_allowed("+445551234567", "", policy))
        self.assertFalse(helper.is_read_allowed("5551234567@example.com", "", policy))
        group_policy = helper.PrivacyPolicy(mode="allowlist", allowlist=("chat123456789",), blocklist=())
        self.assertTrue(helper.is_read_allowed("chat123456789", "+15559876543", group_policy))

    def test_review_group_labels_use_only_visible_contacts(self) -> None:
        policy = helper.PrivacyPolicy(mode="allowlist", allowlist=("chat900000001",), blocklist=())
        msgs = [{"chat_id": "chat900000001", "sender": "+15552348042", "display_name": "",
                 "ts_ns": 1, "ts": "t", "is_from_me": False, "text": "dinner tonight?"}]
        with mock.patch.object(helper, "fetch_messages", return_value=msgs), \
                mock.patch.object(helper, "load_chat_participants",
                                  return_value={"chat900000001": ["+15552348042", "private@example.com"]}):
            out = helper.action_review(
                {"days": 1},
                None,
                {"+15552348042": "Bob Secret", "private@example.com": "Carol Private"},
                policy,
            )
        rendered = json.dumps(out)
        self.assertNotIn("Bob", rendered)
        self.assertNotIn("8042", rendered)
        self.assertNotIn("private@example.com", rendered)
        self.assertEqual(out["needs_reply"][0]["label"], "chat900000001")

    def test_review_group_labels_omit_blocked_handles_in_blocklist_mode(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="blocklist",
            allowlist=(),
            blocklist=("blocked@example.com", "+15559997319"),
        )
        contacts = {
            "+15551112222": "Alice Allowed",
            "blocked@example.com": "Blocked Email",
            "+15559997319": "Blocked Phone",
        }
        msgs = [{"chat_id": "chat900000002", "sender": "+15551112222", "display_name": "",
                 "ts_ns": 1, "ts": "t", "is_from_me": False, "text": "dinner tonight?"}]
        with mock.patch.object(helper, "fetch_messages", return_value=msgs), \
                mock.patch.object(
                    helper,
                    "load_chat_participants",
                    return_value={
                        "chat900000002": ["+15551112222", "blocked@example.com", "+15559997319"]
                    },
                ):
            out = helper.action_review({"days": 1}, None, contacts, policy)
        rendered = json.dumps(out)
        self.assertEqual(out["needs_reply"][0]["label"], "Alice")
        self.assertNotIn("blocked@example.com", rendered)
        self.assertNotIn("Blocked", rendered)
        self.assertNotIn("7319", rendered)
        # Blocked participants must not leak via "& N others" or raw fallback.
        self.assertEqual(
            helper.group_label(["blocked@example.com", "+15559997319"], contacts, policy),
            "",
        )
        self.assertEqual(
            helper.group_label(
                ["+15551112222", "+15551112223", "+15551112224", "blocked@example.com"],
                contacts,
                policy,
            ),
            "Alice, …2223, …2224",
        )
        # Legacy list[str] blocklist and unavailable blocklist fail closed.
        self.assertEqual(
            helper.group_label(
                ["+15551112222", "blocked@example.com"], contacts, ["blocked@example.com"]
            ),
            "Alice",
        )
        unavailable = helper.PrivacyPolicy(
            mode="blocklist", allowlist=(), blocklist=(), blocklist_unavailable=True
        )
        self.assertEqual(
            helper.group_label(["+15551112222"], contacts, unavailable),
            "",
        )

    def test_allowlist_applies_to_contact_lookup(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist",
            allowlist=("alice@example.com",),
            blocklist=(),
        )
        result = helper.action_contacts_lookup(
            {"name": "Example"},
            None,
            {"alice@example.com": "Alice Example", "bob@example.com": "Bob Example"},
            policy,
        )
        self.assertEqual(result["matches"], [{"name": "Alice Example", "email": "alice@example.com"}])

    def test_email_entries_match_exactly(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("alice@example.com",), blocklist=()
        )
        self.assertTrue(helper.is_read_allowed("alice@example.com", "", policy))
        self.assertFalse(helper.is_read_allowed("alice@example.com.evil", "", policy))

    def test_phone_entries_do_not_match_email_handles(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("+15552234567",), blocklist=()
        )
        evil = "5552234567@evil.example"
        self.assertFalse(helper.is_read_allowed(evil, evil, policy))
        self.assertFalse(helper.is_read_allowed("chat5552234567", evil, policy))
        self.assertTrue(helper.is_read_allowed("+15552234567", "+15552234567", policy))
        self.assertTrue(helper.is_read_allowed("5552234567", "", policy))

    def test_email_entries_with_digits_do_not_match_phone_handles(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("5551234567@corp.example",), blocklist=()
        )
        self.assertFalse(helper.is_read_allowed("+15551234567", "+15551234567", policy))
        self.assertTrue(
            helper.is_read_allowed("5551234567@CORP.example", "", policy)
        )

    def test_phone_entries_do_not_match_foreign_numbers_sharing_last10(self) -> None:
        for entry in ("+15552234567", "5552234567", "1 (555) 223-4567"):
            policy = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            self.assertFalse(
                helper.is_read_allowed("+445552234567", "+445552234567", policy), entry
            )
            self.assertTrue(
                helper.is_read_allowed("+15552234567", "+15552234567", policy), entry
            )
        uk = helper.PrivacyPolicy(mode="allowlist", allowlist=("+447700900123",), blocklist=())
        self.assertTrue(helper.is_read_allowed("+447700900123", "", uk))
        self.assertFalse(helper.is_read_allowed("+17700900123", "", uk))

    def test_blocklist_phone_entries_still_block_national_formats(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="blocklist", allowlist=(), blocklist=("07700 900123",)
        )
        self.assertFalse(helper.is_read_allowed("+447700900123", "", policy))
        self.assertTrue(
            helper.is_read_allowed("7700900123@example.com", "7700900123@example.com", policy)
        )

    def test_contact_visibility_uses_last10_keys_for_foreign_entries(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("+447700900123",), blocklist=()
        )
        contacts = {
            "7700900123": "Uma UK",
            "7700900123@example.com": "Not Uma",
        }
        self.assertEqual(helper.filter_contacts(contacts, policy), {"7700900123": "Uma UK"})

    def test_chat_history_by_contact_excludes_email_lookalikes(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist",
            allowlist=("+15551234567", "5551234567@mallory.example"),
            blocklist=(),
        )
        rows = [
            {"chat_id": "+15551234567", "sender": "+15551234567", "text": "bob"},
            {"chat_id": "5551234567@mallory.example", "sender": "5551234567@mallory.example", "text": "mallory"},
            {"chat_id": "+445551234567", "sender": "+445551234567", "text": "foreign"},
        ]

        def history(query: str, contacts: dict[str, str]) -> list[str]:
            chat_filter = helper.resolve_chat_filter(query, contacts)
            matched = [
                r for r in rows
                if helper.chat_filter_matches(r["chat_id"], r["sender"], chat_filter)
            ]
            return [r["text"] for r in helper.apply_read_policy(matched, policy)]

        self.assertEqual(history("Bob", {"5551234567": "Bob Example"}), ["bob"])
        self.assertEqual(history("+1 555 123 4567", {}), ["bob"])
        self.assertEqual(history("+44 5551234567", {}), [])
        self.assertEqual(history("5551234567@mallory.example", {}), ["mallory"])

    def test_chat_filter_query_formats(self) -> None:
        uk = {"chat_id": "+447700900123", "sender": "+447700900123"}
        group = {"chat_id": "chat123456789012", "sender": "+447700900123"}
        for query in ("07700 900123", "+44 7700 900123", "(+44) 7700 900123"):
            f = helper.resolve_chat_filter(query, {})
            self.assertTrue(helper.chat_filter_matches(uk["chat_id"], uk["sender"], f), query)
        self.assertEqual(helper.resolve_chat_filter("Chatfield", {"7700900123": "Ann Chatfield"}), "7700900123")
        for query in ("445551234567", "44 555 123 4567"):
            f = helper.resolve_chat_filter(query, {})
            self.assertTrue(helper.chat_filter_matches("+445551234567", "", f), query)
            self.assertFalse(helper.chat_filter_matches("+15551234567", "", f), query)
        f = helper.resolve_chat_filter("1 555 123 4567", {})
        self.assertFalse(helper.chat_filter_matches("+445551234567", "", f))
        f = helper.resolve_chat_filter("1 512 345 6789", {})
        self.assertTrue(helper.chat_filter_matches("5123456789", "", f))
        for query in ("11 91234 5678", "011 91234 5678", "0055 11 91234 5678"):
            f = helper.resolve_chat_filter(query, {})
            self.assertTrue(helper.chat_filter_matches("+5511912345678", "", f), query)
            self.assertFalse(helper.chat_filter_matches("+5521912345678", "", f), query)
        f = helper.resolve_chat_filter("chat123456789012", {})
        self.assertTrue(helper.chat_filter_matches(group["chat_id"], group["sender"], f))
        self.assertFalse(helper.chat_filter_matches("chat1234567890123", "", f))

    def test_parenthesized_country_code_entries_match(self) -> None:
        policy = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("(+44) 7700 900123",), blocklist=()
        )
        self.assertTrue(helper.is_read_allowed("+447700900123", "+447700900123", policy))
        self.assertFalse(helper.is_read_allowed("+17700900123", "+17700900123", policy))

    def test_unicode_and_tel_formatted_phone_entries_match(self) -> None:
        entries = (
            "+1\u00a0555\u00a0223\u00a04567",
            "\u202d+1 555 223 4567\u202c",
            "+1\u2011555\u2011223\u20114567",
            "+1 555\u2013223\u20134567",
            "555/223-4567",
            "tel:+15552234567",
            "\uff0b\uff11\uff15\uff15\uff15\uff12\uff12\uff13\uff14\uff15\uff16\uff17",
        )
        evil = "5552234567@evil.example"
        for entry in entries:
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertFalse(helper.is_read_allowed("+15552234567", "", block), repr(entry))
            self.assertTrue(helper.is_read_allowed(evil, evil, block), repr(entry))
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            self.assertTrue(helper.is_read_allowed("+15552234567", "", allow), repr(entry))
            self.assertFalse(helper.is_read_allowed("+445552234567", "", allow), repr(entry))
            self.assertFalse(helper.is_read_allowed(evil, evil, allow), repr(entry))

    def test_unicode_minus_keeps_country_code(self) -> None:
        query = "+44 7700\u2212900\u2212123"
        f = helper.resolve_chat_filter(query, {})
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", f))
        self.assertFalse(helper.chat_filter_matches("+1447700900123", "", f))
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(query,), blocklist=())
        self.assertTrue(helper.is_read_allowed("+447700900123", "", allow))
        self.assertFalse(helper.is_read_allowed("+1447700900123", "", allow))

    def test_short_national_contacts_and_bare_chat_filter_and_index(self) -> None:
        # Short national contact key preserved when allowlist has qualified +CC entry
        sg_policy = helper.PrivacyPolicy(mode="allowlist", allowlist=("+6581234567",), blocklist=())
        self.assertEqual(
            helper.filter_contacts({"81234567": "SG Bob", "99999999": "Other"}, sg_policy),
            {"81234567": "SG Bob"},
        )
        # Bare unqualified short entry never authorizes
        bare_policy = helper.PrivacyPolicy(mode="allowlist", allowlist=("81234567",), blocklist=())
        self.assertEqual(helper.filter_contacts({"81234567": "SG Bob"}, bare_policy), {})
        # 10-digit national contact ("06 12 34 56 78") visible for qualified "+33 6 12 34 56 78"
        fr_policy = helper.PrivacyPolicy(mode="allowlist", allowlist=("+33 6 12 34 56 78",), blocklist=())
        self.assertEqual(
            helper.filter_contacts({"0612345678": "FR Alice", "2125550123": "US Bob"}, fr_policy),
            {"0612345678": "FR Alice"},
        )

        # Partial queries must not match inferred country codes on bare NANP handles
        self.assertFalse(helper.chat_filter_matches("2125550123", "", "1212"))
        self.assertTrue(helper.chat_filter_matches("+12125550123", "", "1212"))
        self.assertTrue(helper.chat_filter_matches("2125550123", "", "212"))

        # Bare handles are not split as E.164 and do not drop significant leading zeros
        self.assertFalse(helper.chat_filter_matches("6581234567", "", "081234567"))
        self.assertFalse(helper.chat_filter_matches("61234567", "", "061234567"))
        self.assertTrue(helper.chat_filter_matches("061234567", "", "061234567"))
        self.assertTrue(helper.chat_filter_matches("+39061234567", "", "061234567"))
        self.assertFalse(helper.chat_filter_matches("+3961234567", "", "061234567"))
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", "07700 900123"))
        self.assertFalse(helper.chat_filter_matches("79123456789", "", "8 912 345 6789"))
        self.assertTrue(helper.chat_filter_matches("+79123456789", "", "8 912 345 6789"))

        # National contact lookup uses O(1) _ContactsDict index, invalidates on mutation, and preserves ambiguity check
        contacts = helper._ContactsDict({"+447700900123": "UK Alice"})
        self.assertEqual(helper.lookup_name("07700 900123", "", contacts), "UK Alice")
        with mock.patch.object(helper, "_split_cc", side_effect=AssertionError("should reuse index")):
            self.assertEqual(helper.lookup_name("07700 900123", "", contacts), "UK Alice")
        contacts["+447700900123"] = "UK Alice Renamed"
        self.assertEqual(helper.lookup_name("07700 900123", "", contacts), "UK Alice Renamed")
        ambiguous = helper._ContactsDict({"+447700900123": "UK Alice", "+337700900123": "FR Bob"})
        self.assertEqual(helper.lookup_name("07700 900123", "", ambiguous), "")

        # Unambiguous bare NANP handle must not resolve to an unrelated foreign contact
        self.assertEqual(helper.lookup_name("2125551234", "", {"+442125551234": "UK Bob"}), "")
        # _contact_keys must not synthesize trunk-zero key for _KEEP_ZERO_CC countries (+39)
        self.assertNotIn("0612345678", helper._contact_keys("+39612345678"))
        self.assertEqual(helper.lookup_name("+39612345678", "", {"0612345678": "Rome"}), "")

        # Bare national blocklist entry ("06 12 34 56 78") blocks bare handle without trunk 0 ("612345678")
        fr_block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("06 12 34 56 78",))
        self.assertTrue(helper.is_blocked("612345678", "", fr_block))
        self.assertFalse(helper.is_blocked("612345678@evil.com", "", fr_block))

        # Short national contact-name search uses national: prefix (never arbitrary suffix endswith)
        sg_filter = helper.resolve_chat_filter("SG Bob", {"81234567": "SG Bob"})
        self.assertEqual(sg_filter, "national:81234567")
        self.assertTrue(helper.chat_filter_matches("81234567", "", sg_filter))
        self.assertTrue(helper.chat_filter_matches("+6581234567", "", sg_filter))
        self.assertFalse(helper.chat_filter_matches("+141581234567", "", sg_filter))

        # Bare 11-digit NANP contact preserves +1 country code so it cannot match foreign allowlist
        nanp11 = helper._normalize_handle("12125550123")
        self.assertEqual(nanp11, "+12125550123")
        uk_allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+442125550123",), blocklist=())
        self.assertFalse(helper.is_contact_visible(nanp11, uk_allow))

        # Qualified short-international blocklist entry blocks bare handle with identical digits
        fo_block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+298123456",))
        self.assertTrue(helper.is_blocked("298123456", "", fo_block))
        self.assertFalse(helper.is_blocked("298123456@evil.com", "", fo_block))

        # Bare-international (>10 digits) fallback in chat_filter_matches for trunk-0 queries
        self.assertTrue(helper.chat_filter_matches("447700900123", "", "07700900123"))

        # configure_allowlist rejects malformed double-plus phone numbers
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "codex_configure_allowlist", REPO_ROOT / "tools" / "configure_allowlist.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with self.assertRaises(ValueError):
            mod.validate_entry("++442071234567")

        # action_contacts_lookup preserves full digits for bare numbers >10 digits
        open_policy = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=())
        with mock.patch.object(helper, "bridge_role", return_value="host"):
            res = helper.action_contacts_lookup({"name": "UK"}, None, {"07700900123": "UK Bare"}, open_policy)
        self.assertEqual(
            res["matches"],
            [{"name": "UK Bare", "phone_last10": "7700900123", "phone": "07700900123"}],
        )

    def test_sms_suffixed_chat_db_handles_are_phones(self) -> None:
        for handle in (
            "+15551234567(smsfp)", "+15551234567(smsft)", "+15551234567(smsft_rm)",
            "+15551234567(smsfp_rm)", "+15551234567(smsft_fi)", "+15551234567(filtered)",
        ):
            block = helper.PrivacyPolicy(
                mode="blocklist", allowlist=(), blocklist=("+1 555 123 4567",)
            )
            self.assertFalse(helper.is_read_allowed(handle, handle, block), handle)
            allow = helper.PrivacyPolicy(
                mode="allowlist", allowlist=("+15551234567",), blocklist=()
            )
            self.assertTrue(helper.is_read_allowed(handle, "", allow), handle)
            uk = helper.PrivacyPolicy(
                mode="allowlist", allowlist=("+445551234567",), blocklist=()
            )
            self.assertFalse(helper.is_read_allowed(handle, "", uk), handle)
            f = helper.resolve_chat_filter("+1 555 123 4567", {})
            self.assertTrue(helper.chat_filter_matches(handle, "", f), handle)
            f = helper.resolve_chat_filter("555 123 4567", {})
            self.assertTrue(helper.chat_filter_matches(handle, "", f), handle)

    def test_bare_non_nanp_allowlist_entries_need_country_code(self) -> None:
        bare = helper.PrivacyPolicy(mode="allowlist", allowlist=("11 91234 5678",), blocklist=())
        self.assertFalse(helper.is_read_allowed("+11912345678", "", bare))
        self.assertFalse(helper.is_read_allowed("+5511912345678", "", bare))
        self.assertFalse(helper.is_read_allowed("11912345678", "", bare))
        for entry in ("+55 11 91234 5678", "0055 11 91234 5678"):
            br = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            self.assertTrue(helper.is_read_allowed("+5511912345678", "", br), entry)
            self.assertFalse(helper.is_read_allowed("+11912345678", "", br), entry)
        nanp = helper.PrivacyPolicy(mode="allowlist", allowlist=("1 555 223 4567",), blocklist=())
        self.assertTrue(helper.is_read_allowed("+15552234567", "", nanp))

    def test_double_zero_queries_keep_country_code(self) -> None:
        f = helper.resolve_chat_filter("001234567890", {})
        self.assertTrue(helper.chat_filter_matches("+1234567890", "", f))
        self.assertFalse(helper.chat_filter_matches("+441234567890", "", f))
        f = helper.resolve_chat_filter("0044 7700 900123", {})
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", f))
        self.assertFalse(helper.chat_filter_matches("+3547700900123", "", f))

    def test_double_zero_short_international_numbers(self) -> None:
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("00298123456",))
        self.assertFalse(helper.is_read_allowed("+298123456", "", block))
        self.assertTrue(helper.is_read_allowed("+1298123456", "", block))
        png = "006771234"
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(png,), blocklist=())
        self.assertTrue(helper.is_read_allowed("+6771234", "", allow))
        self.assertFalse(helper.is_read_allowed("6771234@evil.example", "", allow))
        self.assertFalse(helper.is_read_allowed("+16771234", "", allow))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(png,))
        self.assertFalse(helper.is_read_allowed("+6771234", "", block))
        self.assertTrue(helper.is_read_allowed("6771234@evil.example", "", block))

    def test_double_zero_blocklist_hides_contacts(self) -> None:
        key = helper._normalize_handle("00298123456")
        self.assertEqual(key, "+298123456")
        contacts = {key: "Faroe Friend", "5551234567": "Bob"}
        for entry in ("00298123456", "+298 123456"):
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertEqual(helper.filter_contacts(contacts, block), {"5551234567": "Bob"}, entry)

    def test_truncated_double_zero_contact_keys_stay_blocked(self) -> None:
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+440012345678",))
        self.assertEqual(helper.filter_contacts({"0012345678": "Blocked"}, block), {})

    def test_trunk_zero_national_queries(self) -> None:
        f = helper.resolve_chat_filter("06 12 34 56 78", {})
        self.assertTrue(helper.chat_filter_matches("+33612345678", "", f))
        self.assertFalse(helper.chat_filter_matches("612345678@evil.example", "", f))
        self.assertFalse(helper.chat_filter_matches("chat612345678", "", f))

    def test_parenthesized_trunk_zero_after_country_code(self) -> None:
        for entry in ("+44 (0)20 7946 0958", "0044 (0) 20 7946 0958"):
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            self.assertTrue(helper.is_read_allowed("+442079460958", "", allow), entry)
            self.assertFalse(helper.is_read_allowed("+4402079460958", "", allow), entry)
            f = helper.resolve_chat_filter(entry, {})
            self.assertTrue(helper.chat_filter_matches("+442079460958", "", f), entry)
            self.assertEqual(configure_allowlist.validate_entry(entry), entry)

    def test_short_international_contact_keys(self) -> None:
        self.assertEqual(helper._normalize_handle("+298 123456"), "+298123456")
        self.assertEqual(helper._normalize_handle("298123456"), "298123456")
        self.assertFalse(
            helper.is_contact_visible(
                "298123456",
                helper.PrivacyPolicy(mode="allowlist", allowlist=("+298123456",), blocklist=()),
            )
        )
        contacts = {"+298123456": "Faroe Friend", "5551234567": "Bob"}
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("00298123456",))
        self.assertEqual(helper.filter_contacts(contacts, block), {"5551234567": "Bob"})
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+298123456",), blocklist=())
        self.assertEqual(helper.filter_contacts(contacts, allow), {"+298123456": "Faroe Friend"})
        f = helper.resolve_chat_filter("Faroe", contacts)
        self.assertTrue(helper.chat_filter_matches("+298123456", "", f))
        self.assertFalse(helper.chat_filter_matches("+1298123456", "", f))

    def test_non_numeric_group_ids_match_exactly(self) -> None:
        for gid in ("chatABC", "chatA1234567890", "chat;-;x.y", "CHATabc123"):
            f = helper.resolve_chat_filter(gid, {})
            self.assertEqual(f, gid)
            self.assertTrue(helper.chat_filter_matches(gid, "", f), gid)
            self.assertFalse(helper.chat_filter_matches(gid + "123", "", f), gid)
            self.assertFalse(helper.chat_filter_matches("+11234567890", "+11234567890", f), gid)
        contacts = {"7700900123": "Ann Chatfield"}
        self.assertEqual(helper.resolve_chat_filter("chatfield", contacts), "7700900123")
        self.assertEqual(helper.resolve_chat_filter("Chatfield", contacts), "7700900123")

    def test_significant_zero_after_country_code_is_kept(self) -> None:
        for entry in ("+39 (0)6 12345678", "0039 (0)6 12345678"):
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            self.assertTrue(helper.is_read_allowed("+390612345678", "", allow), entry)
            self.assertFalse(helper.is_read_allowed("+39612345678", "", allow), entry)
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertTrue(helper.is_blocked("+390612345678", "", block), entry)
            f = helper.resolve_chat_filter(entry, {})
            self.assertTrue(helper.chat_filter_matches("+390612345678", "", f), entry)

    def test_contact_keys_do_not_collide_across_countries(self) -> None:
        sydney = {helper._normalize_handle("02 9812 3456"): "Sydney Office"}
        for entry in ("+298123456", "00298123456", "+12345678"):
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            self.assertEqual(helper.filter_contacts(sydney, allow), {}, entry)
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+12345678",), blocklist=())
        self.assertEqual(helper.filter_contacts({"0012345678": "Truncated"}, allow), {})
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("0012345678",))
        self.assertTrue(helper.is_blocked("+12345678", "", block))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+67712345",))
        self.assertTrue(helper.is_blocked("0067712345", "0067712345", block))
        self.assertEqual(helper.filter_contacts({"0067712345": "Maybe"}, block), {})
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+35412345",))
        self.assertTrue(helper.is_blocked("0035412345", "0035412345", block))

    def test_contact_keys_drop_trunk_zero(self) -> None:
        key = helper._normalize_handle("+33 (0)6 12 34 56 78")
        self.assertEqual(key, "+33612345678")
        contacts = {key: "Claire"}
        allow = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("+33 (0)6 12 34 56 78",), blocklist=()
        )
        self.assertEqual(helper.filter_contacts(contacts, allow), contacts)
        self.assertEqual(helper.lookup_name("+33612345678", "+33612345678", contacts), "Claire")
        f = helper.resolve_chat_filter("Claire", contacts)
        self.assertTrue(helper.chat_filter_matches("+33612345678", "", f))

    def test_blocklist_non_phone_ids_with_digits_match_exactly(self) -> None:
        for entry in ("urn:biz:12345678-1234-1234-1234-123456789012", "a1b2c3d4e5f6a7b8c9d0"):
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertTrue(helper.is_blocked(entry, entry, block), entry)
            self.assertTrue(helper.is_blocked(entry.upper(), "", block), entry)

    def test_long_double_zero_blocklist_keeps_raw_digits(self) -> None:
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("00123456789",))
        self.assertTrue(helper.is_blocked("+123456789", "", block))
        self.assertTrue(helper.is_blocked("0123456789", "0123456789", block))
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("00298123456",), blocklist=())
        self.assertEqual(helper.filter_contacts({"0298123456": "Sydney"}, allow), {})

    def test_short_numeric_queries_match_phones_only(self) -> None:
        for q in ("555123", "555-123"):
            f = helper.resolve_chat_filter(q, {})
            self.assertTrue(helper.chat_filter_matches("+15555551234", "", f), q)
            self.assertTrue(helper.chat_filter_matches("+1212555123", "", f), q)
            self.assertFalse(helper.chat_filter_matches("+12125550000", "", f), q)
            self.assertFalse(helper.chat_filter_matches("555123@example.com", "", f), q)
            self.assertFalse(helper.chat_filter_matches("chat555123", "", f), q)

    def test_area_code_query_matches_phone_chats(self) -> None:
        f = helper.resolve_chat_filter("415", {})
        self.assertTrue(helper.chat_filter_matches("+14155552671", "", f))
        self.assertFalse(helper.chat_filter_matches("+12125552671", "", f))
        self.assertFalse(helper.chat_filter_matches("415@example.com", "", f))
        self.assertFalse(helper.chat_filter_matches("chat415", "", f))
        f = helper.resolve_chat_filter("06 12 34 56 78", {})
        self.assertTrue(helper.chat_filter_matches("+33612345678", "", f))
        self.assertFalse(helper.chat_filter_matches("+336123456789", "", f))

    def test_ten_digit_e164_contacts_fall_back_to_bare_key(self) -> None:
        for handle in ("+4532123456", "+6591234567"):
            self.assertEqual(
                helper._contact_keys(handle),
                [handle, handle[1:], "0" + handle[3:], handle[3:], "011" + handle[1:]],
            )
            self.assertEqual(helper.lookup_name(handle, "", {handle[1:]: "Saved bare"}), "Saved bare")
        self.assertEqual(
            helper._contact_keys("+298123456"),
            ["+298123456", "298123456", "0123456", "123456", "011298123456"],
        )

    def test_bare_nanp_needs_valid_exchange_digit(self) -> None:
        for entry in ("2120123456", "212 112 3456", "1 212 012 3456"):
            self.assertEqual(helper._phone_e164(entry), "", entry)
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            self.assertFalse(helper.is_read_allowed("+1" + entry.replace(" ", "")[-10:], "", allow), entry)
            with self.assertRaises(ValueError):
                configure_allowlist.validate_entry(entry)
        self.assertEqual(helper._phone_e164("212 212 3456"), "12122123456")
        self.assertEqual(helper._phone_e164("1 212 212 3456"), "12122123456")
        self.assertEqual(configure_allowlist.validate_entry("212 212 3456"), "212 212 3456")

    def test_contact_name_query_finds_national_trunk_handle(self) -> None:
        contacts = {"+447700900123": "Alice"}
        want = helper.resolve_chat_filter("Alice", contacts)
        self.assertEqual(want, "+447700900123")
        self.assertTrue(helper.chat_filter_matches("07700900123", "", want))
        self.assertTrue(helper.chat_filter_matches("07700 900123", "", want))
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", want))
        self.assertFalse(helper.chat_filter_matches("07700900124", "", want))
        self.assertFalse(helper.chat_filter_matches("7700900123@example.com", "", want))
        self.assertFalse(helper.chat_filter_matches("+337700900123", "", want))
        self.assertFalse(helper.chat_filter_matches("05552234567", "", "+15552234567"))
        self.assertFalse(helper.chat_filter_matches("07700900123", "", "+4427700900123"))

    def test_country_coded_blocklist_entry_blocks_short_national_handle(self) -> None:
        for entry in ("+65 8123 4567", "0065 8123 4567", "Bob: +65 8123 4567"):
            p = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            for handle in ("81234567", "8123 4567", "081234567"):
                self.assertFalse(helper.is_read_allowed(handle, "", p), (entry, handle))
            self.assertTrue(helper.is_read_allowed("81234568", "", p), entry)
            self.assertTrue(helper.is_read_allowed("81234567@example.com", "", p), entry)
            self.assertTrue(helper.is_read_allowed("chat81234567", "", p), entry)
        nanp = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+1 555 223 4567",))
        self.assertTrue(helper.is_read_allowed("2234567", "", nanp))
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+65 8123 4567",), blocklist=())
        self.assertFalse(helper.is_read_allowed("81234567", "", allow))

    def test_blocklist_blocks_handles_with_dialing_pauses(self) -> None:
        p = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+12125550123",))
        for handle in (
            "+1,2125550123",
            "+1;2125550123",
            "+1 212,555,0123",
            "2125550123;",
            "2125550123,,123",
            "tel:+1,2125550123",
            "tel:2125550123;123",
        ):
            self.assertFalse(helper.is_read_allowed(handle, "", p), handle)
        for handle in ("+1,2125550124", "2125550123@x.com", "chat2125550123"):
            self.assertTrue(helper.is_read_allowed(handle, "", p), handle)
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+12125550123",), blocklist=())
        self.assertFalse(helper.is_read_allowed("+1,2125550123", "", allow))

    def test_contact_keys_skip_group_ids(self) -> None:
        self.assertEqual(helper._contact_keys("chat2125550123"), [])
        self.assertEqual(helper.lookup_name("chat2125550123", "", {"+12125550123": "Bob"}), "")
        self.assertEqual(helper._contact_keys("2125550123"), ["2125550123", "+12125550123"])

    def test_six_digit_national_numbers_and_hex_group_ids(self) -> None:
        faroe = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+298 123456",))
        self.assertFalse(helper.is_read_allowed("123456", "", faroe))
        self.assertFalse(helper.is_read_allowed("0123456", "", faroe))
        self.assertTrue(helper.is_read_allowed("23456", "", faroe))
        self.assertTrue(helper.is_read_allowed("123457", "", faroe))
        self.assertTrue(helper.chat_filter_matches("123456", "", "+298123456"))
        self.assertFalse(helper._national_matches("12345", "29812345"))
        self.assertEqual(helper._national_contact_name("123456", {"+298123456": "Ole"}), "Ole")
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+298 123456",), blocklist=())
        self.assertFalse(helper.is_read_allowed("123456", "", allow))
        contacts = {"+15552234567": "Chatabcdef Smith", "+15553334567": "Ann Chatfield"}
        self.assertEqual(helper.resolve_chat_filter("chatabcdef", contacts), "chatabcdef")
        self.assertEqual(helper.resolve_chat_filter("Chatfield", contacts), "+15553334567")

    def test_sms_scheme_and_long_bare_contact_keys(self) -> None:
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+12125550123",))
        for handle in ("sms:+12125550123", "SMS:2125550123", "smsto:+12125550123", "sms://+1 212 555 0123"):
            self.assertFalse(helper.is_read_allowed(handle, "", block), handle)
            self.assertFalse(helper.is_contact_visible(handle, block), handle)
        us = helper.PrivacyPolicy(mode="allowlist", allowlist=("+17700900123",), blocklist=())
        uk = helper.PrivacyPolicy(mode="allowlist", allowlist=("+447700900123",), blocklist=())
        for number in ("447700900123", "44 7700 900123", "07700 900123"):
            key = helper._normalize_handle(number)
            self.assertNotEqual(key, "7700900123", number)
            self.assertFalse(helper.is_contact_visible(key, us), number)
            self.assertTrue(helper.is_contact_visible(key, uk), number)
        self.assertTrue(helper.is_contact_visible("7700900123", us))
        self.assertEqual(helper._normalize_handle("1 555 223 4567"), "+15552234567")
        self.assertEqual(helper.lookup_name("+447700900123", "", {"447700900123": "Ann"}), "Ann")
        self.assertEqual(helper.lookup_name("+447700900123", "", {"07700900123": "Ann"}), "Ann")
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", "07700900123"))

    def test_ambiguous_bare_allowlist_entry_and_contact_key_order(self) -> None:
        legacy = helper.PrivacyPolicy(mode="allowlist", allowlist=("447700900123",), blocklist=())
        for key in ("7700900123", "447700900123", "+447700900123"):
            self.assertFalse(helper.is_contact_visible(key, legacy), key)
        self.assertFalse(helper.is_read_allowed("+447700900123", "", legacy))
        nanp = helper.PrivacyPolicy(mode="allowlist", allowlist=("555 223 4567",), blocklist=())
        self.assertTrue(helper.is_contact_visible("5552234567", nanp))
        self.assertEqual(
            helper._contact_keys("+447700900123"),
            ["+447700900123", "447700900123", "07700900123", "011447700900123", "7700900123"],
        )
        contacts = {"7700900123": "Other", "07700900123": "Ann"}
        self.assertEqual(helper.lookup_name("+447700900123", "", contacts), "Ann")

    def test_short_bare_blocklist_entries_and_other_dialing_prefixes(self) -> None:
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("81234567",))
        for handle in ("+6581234567", "+65 8123 4567", "006581234567", "81234567"):
            self.assertFalse(helper.is_read_allowed(handle, "", block), handle)
        for handle in ("+6581234568", "+16581234567", "81234567@x.com", "chat81234567"):
            self.assertTrue(helper.is_read_allowed(handle, "", block), handle)
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("81234567",), blocklist=())
        self.assertFalse(helper.is_read_allowed("+6581234567", "", allow))
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", "07700900123"))
        self.assertTrue(helper.chat_filter_matches("447700900123", "", "07700900123"))
        self.assertFalse(helper.chat_filter_matches("7700900123", "", "07700900123"))
        self.assertTrue(helper.chat_filter_matches("07700900123", "", "07700900123"))
        self.assertFalse(helper.chat_filter_matches("+17700900123", "", "07700900123"))
        self.assertFalse(helper.chat_filter_matches("+4417700900123", "", "07700900123"))
        self.assertFalse(helper.chat_filter_matches("+4427700900123", "", "07700900123"))
        self.assertTrue(helper.chat_filter_matches("+39061234567", "", "061234567"))
        saved = {
            "+447700900123": "011 44 7700 900123",
            "+79123456789": "8 (912) 345-67-89",
            "+36201234567": "06 20 123 4567",
        }
        policy = helper.PrivacyPolicy(mode="allowlist", allowlist=tuple(saved), blocklist=())
        other = helper.PrivacyPolicy(mode="allowlist", allowlist=("+17700900123",), blocklist=())
        for e164, number in saved.items():
            key = helper._normalize_handle(number)
            self.assertIn(key, helper._contact_keys(e164), number)
            self.assertEqual(helper.lookup_name(e164, "", {key: "Ann"}), "Ann", number)
            self.assertTrue(helper.is_contact_visible(key, policy), number)
            self.assertFalse(helper.is_contact_visible(key, other), number)
            self.assertFalse(helper.is_read_allowed(key, "", policy), number)

    def test_chat_filter_keeps_trunk_and_exit_prefixes(self) -> None:
        f = helper.resolve_chat_filter("07700900123", {})
        self.assertEqual(f, "07700900123")
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", f))
        self.assertFalse(helper.chat_filter_matches("+4417700900123", "", f))
        f = helper.resolve_chat_filter("011 44 7700 900123", {})
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", f))
        self.assertFalse(helper.chat_filter_matches("+11447700900123", "", f))
        self.assertEqual(helper.resolve_chat_filter("0114 234 5678", {}), "01142345678")
        f = helper.resolve_chat_filter("8 912 345 67 89", {})
        self.assertTrue(helper.chat_filter_matches("+79123456789", "", f))
        self.assertFalse(helper.chat_filter_matches("+79123456780", "", f))
        self.assertTrue(helper.chat_filter_matches("89123456789", "", "+79123456789"))
        self.assertEqual(helper._contact_keys("5551234567"), ["5551234567", "+15551234567"])
        self.assertEqual(helper.lookup_name("5551234567", "", {"+15551234567": "Bob"}), "Bob")
        self.assertEqual(helper.lookup_name("15551234567", "", {"+15551234567": "Bob"}), "Bob")
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+15551234567",), blocklist=())
        self.assertFalse(helper.is_read_allowed("5551234567", "", allow))

    def test_tel_uri_parameters_and_short_011_queries(self) -> None:
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+12125550123",))
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+12125550123",), blocklist=())
        for handle in (
            "tel:+12125550123;phone-context=example.com",
            "tel:2125550123;phone-context=+1",
            "sms:+1-212-555-0123;isub=1234",
            "tel:+1,2125550123;ext=5",
        ):
            self.assertFalse(helper.is_read_allowed(handle, "", block), handle)
            self.assertFalse(helper.is_read_allowed(handle, "", allow), handle)
        self.assertTrue(helper.is_read_allowed("tel:+12125550124;phone-context=x", "", block))
        f = helper.resolve_chat_filter("011 298 123456", {})
        self.assertTrue(helper.chat_filter_matches("+298123456", "", f))
        self.assertFalse(helper.chat_filter_matches("+298123457", "", f))
        f = helper.resolve_chat_filter("0114 234 5678", {})
        self.assertTrue(helper.chat_filter_matches("+441142345678", "", f))
        self.assertFalse(helper.chat_filter_matches("+42345678", "", f))
        self.assertFalse(helper.chat_filter_matches("+4232345678", "", f))
        f = helper.resolve_chat_filter("0114 412 3456", {})
        self.assertTrue(helper.chat_filter_matches("+441144123456", "", f))
        self.assertFalse(helper.chat_filter_matches("+44123456", "", f))

    def test_00_chat_filter_and_formatted_short_blocklist_entry(self) -> None:
        self.assertTrue(helper.chat_filter_matches("+447700900123", "", "00447700900123"))
        self.assertTrue(helper.chat_filter_matches("07700900123", "", "0044 7700 900123"))
        self.assertFalse(helper.chat_filter_matches("+4417700900123", "", "00447700900123"))
        self.assertFalse(helper.chat_filter_matches("+17700900123", "", "00447700900123"))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("8123 4567",))
        for handle in ("81234567", "8123-4567", "081234567", "+6581234567"):
            self.assertFalse(helper.is_read_allowed(handle, "", block), handle)
        for handle in ("81234568", "81234567@x.com", "chat81234567", "181234567"):
            self.assertTrue(helper.is_read_allowed(handle, "", block), handle)
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("8123 4567",), blocklist=())
        self.assertFalse(helper.is_read_allowed("81234567", "", allow))

    def test_long_and_trunk_national_contact_keys_and_short_plus_filters(self) -> None:
        for e164, saved in (
            ("+5511912345678", "11 91234 5678"),
            ("+8613800138000", "138 0013 8000"),
            ("+33612345678", "06 12 34 56 78"),
        ):
            key = helper._normalize_handle(saved)
            self.assertIn(key, helper._contact_keys(e164), saved)
            self.assertEqual(helper.lookup_name(e164, "", {key: "Ann"}), "Ann", saved)
        self.assertNotIn("5552234567", helper._contact_keys("+15552234567")[:2])
        self.assertFalse(helper.chat_filter_matches("12345", "", "+12345"))
        self.assertFalse(helper.chat_filter_matches("12345(smsfp)", "", "+12345"))
        self.assertTrue(helper.chat_filter_matches("+12345", "", "+12345"))
        self.assertFalse(helper.chat_filter_matches("+4412345", "", "+12345"))

    def test_ten_digit_national_blocklist_entry_blocks_country_number(self) -> None:
        for entry in ("06 12 34 56 78", "0612345678", "Marie: 06 12 34 56 78"):
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            for handle in ("+33612345678", "+33 6 12 34 56 78", "0033612345678", "0612345678"):
                self.assertFalse(helper.is_read_allowed(handle, "", block), (entry, handle))
            for handle in ("+33612345679", "+3312345678", "0612345678@x.com", "chat0612345678"):
                self.assertTrue(helper.is_read_allowed(handle, "", block), (entry, handle))
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("06 12 34 56 78",), blocklist=())
        self.assertFalse(helper.is_read_allowed("+33612345678", "", allow))

    def test_short_national_contacts_show_names(self) -> None:
        for saved in ("81234567", "8123 4567", "081234567"):
            key = helper._normalize_handle(saved)
            self.assertEqual(helper.lookup_name("+6581234567", "", {key: "Wei"}), "Wei", saved)
            self.assertEqual(helper.lookup_name("+16581234567", "", {key: "Wei"}), "", saved)
        for handle in ("81234567@x.com", "chat81234567", "urn:81234567", "12345"):
            self.assertNotEqual(helper._normalize_handle(handle), "81234567", handle)
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+6581234567",), blocklist=())
        self.assertTrue(helper.is_contact_visible("81234567", allow))
        self.assertFalse(helper.is_read_allowed("81234567", "", allow))

    def test_short_contacts_keys_for_short_numbers_and_name_filters(self) -> None:
        self.assertIn("212345", helper._contact_keys("+298212345"))
        self.assertNotIn("8212345", helper._contact_keys("+298212345"))
        self.assertEqual(helper.lookup_name("+298212345", "", {"212345": "Ole"}), "Ole")
        self.assertEqual(helper._contact_keys("+1234567"), ["+1234567"])
        contacts = {"81234567": "Wei Tan", "+6581234567": "Wei Tan", "812345": "Ole"}
        self.assertEqual(helper.resolve_chat_filter("Wei", contacts), "+6581234567")
        self.assertEqual(helper.resolve_chat_filter("Ole", contacts), "Ole")
        f = helper.resolve_chat_filter("Ole", contacts)
        self.assertFalse(helper.chat_filter_matches("+44812345999", "", f))
        self.assertEqual(
            helper.resolve_chat_filter("Tan", {"81234567": "Ann Tan", "+15552234567": "Bo Tan"}),
            "+15552234567",
        )

    def test_opaque_chat_filters_match_exactly(self) -> None:
        uuid = "3F2504E0-4F89-11D3-9A0C-0305E82C3301"
        for q in (uuid, "urn:biz:12345", "URN:biz:2125550123"):
            f = helper.resolve_chat_filter(q, {})
            self.assertTrue(helper.chat_filter_matches(q, "", f), q)
            self.assertTrue(helper.chat_filter_matches(q.lower(), "", f), q)
            for other in ("x" + q, q + "x", "chat" + q, q + "@evil.example"):
                self.assertFalse(helper.chat_filter_matches(other, "", f), (q, other))
        self.assertFalse(helper.chat_filter_matches("+12125550123", "", "URN:biz:2125550123"))

    def test_numeric_uuid_handles_and_stacked_tags(self) -> None:
        uuid = "12345678-1234-1234-1234-123456789012"
        for q in ("3456789012", "123456789012", "+123456789012", "1234"):
            self.assertFalse(helper.chat_filter_matches(uuid, "", q), q)
            self.assertFalse(helper.chat_filter_matches("urn:" + uuid, "", q), q)
        self.assertTrue(helper.chat_filter_matches(uuid, "", uuid))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+12125550123",))
        for handle in (
            "+12125550123(smsfp)(filtered)",
            "+12125550123 (smsfp) (filtered)",
            "tel:+12125550123(smsfp)(filtered)(x)",
        ):
            self.assertFalse(helper.is_read_allowed(handle, handle, block), handle)
        self.assertEqual(helper._clean_phone("+1 212 555 0123(smsfp)(filtered)"), "+1 212 555 0123")
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+12125550123",), blocklist=())
        self.assertTrue(helper.is_read_allowed("+12125550123(smsfp)(filtered)", "", allow))
        self.assertFalse(helper.is_read_allowed("+12125550123(smsfp)@evil.example", "", allow))

    def test_leading_service_codes_still_block(self) -> None:
        handles = (
            "*672125550123",
            "*67 212-555-0123",
            "#31#+12125550123",
            "*31#+1 212 555 0123",
            "*82*672125550123",
            "tel:*67+12125550123",
        )
        for entry in ("2125550123", "+12125550123"):
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            for handle in handles:
                self.assertFalse(helper.is_read_allowed(handle, handle, block), (entry, handle))
            for handle in ("*672125550124", "#31#+12125550124", "*67@evil.example"):
                self.assertTrue(helper.is_read_allowed(handle, handle, block), (entry, handle))
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            for handle in handles:
                self.assertFalse(helper.is_read_allowed(handle, handle, allow), (entry, handle))

    def test_national_matches_shared_rules(self) -> None:
        italy = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+39 06 1234567",))
        self.assertFalse(helper.is_read_allowed("061234567", "", italy))
        self.assertTrue(helper.is_read_allowed("61234567", "", italy))
        self.assertTrue(helper.chat_filter_matches("81234567", "", "+6581234567"))
        self.assertTrue(helper.chat_filter_matches("081234567", "", "+6581234567"))
        self.assertTrue(helper.chat_filter_matches("061234567", "", "+39061234567"))
        self.assertFalse(helper.chat_filter_matches("4155552671", "", "+444155552671"))
        self.assertFalse(helper._national_matches("4155552671", "444155552671"))
        us = {"+15551234567": "Bob"}
        for handle in ("0551234567", "chat0551234567", "chat05551234567", "05551234567@x.com"):
            self.assertEqual(helper._national_contact_name(handle, us), "", handle)
        self.assertEqual(helper._national_contact_name("81234567", {"+6581234567": "Wei"}), "Wei")
        self.assertFalse(helper._national_matches("0044123456789", "3344123456789"))
        self.assertFalse(helper._national_matches("00 44 1234 56789", "3344123456789"))
        self.assertTrue(helper._national_matches("044123456789", "3344123456789"))
        with mock.patch.object(helper, "_national_contact_name") as fallback:
            self.assertEqual(helper._resolve_contact_name("+6581234567", {"+6581234567": "Wei"}), "Wei")
            fallback.assert_not_called()

    def test_contact_query_finds_bare_international_handle(self) -> None:
        self.assertTrue(helper.chat_filter_matches("447700900123", "", "+447700900123"))
        # Bare US-shaped handles still read as +1 for exact matching...
        self.assertFalse(helper.chat_filter_matches("6592234567", "", "+6592234567"))
        # ...so a +CC lookup never finds them as a national number.
        self.assertFalse(helper.chat_filter_matches("2079460958", "", "+442079460958"))
        # 770 090 0123 is not NANP (exchange starts with 0), so it is the UK number.
        self.assertTrue(helper.chat_filter_matches("7700900123", "", "+44 7700 900123"))
        self.assertTrue(helper.chat_filter_matches("07700900123", "", "+44 7700 900123"))
        self.assertTrue(helper.chat_filter_matches("02079460958", "", "+442079460958"))
        self.assertFalse(helper.chat_filter_matches("2079460959", "", "+442079460958"))
        self.assertEqual(helper._national_contact_name("2079460958", {"+442079460958": "Ann"}), "")
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+442079460958",), blocklist=())
        self.assertFalse(helper.is_read_allowed("2079460958", "", allow))
        self.assertTrue(helper.chat_filter_matches("+6592234567", "", "+6592234567"))
        # 659 123 4567 can't be a US number (exchange starts with 1), so it is +65.
        self.assertTrue(helper.chat_filter_matches("6591234567", "", "+6591234567"))
        self.assertEqual(helper._national_contact_name("6592234567", {"+6592234567": "Wei"}), "")
        self.assertEqual(helper._national_contact_name("+4477009", {"+4477009": "A"}), "")
        self.assertFalse(helper.chat_filter_matches("447700900124", "", "+447700900123"))
        self.assertFalse(helper.chat_filter_matches("+4447700900123", "", "+447700900123"))

    def test_national_trunk_handle_finds_unique_country_coded_contact(self) -> None:
        contacts = {"+447700900123": "Alice"}
        self.assertEqual(helper.lookup_name("07700900123", "", contacts), "Alice")
        self.assertEqual(helper._resolve_contact_name("07700 900123", contacts), "")
        both = {"+447700900123": "Alice", "+337700900123": "Bob"}
        self.assertEqual(helper.lookup_name("07700900123", "", both), "")
        self.assertEqual(helper.lookup_name("0123", "", {"+44123": "X"}), "")
        allow = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("+447700900123",), blocklist=()
        )
        self.assertFalse(helper.is_read_allowed("07700900123", "", allow))

    def test_bare_international_handle_finds_country_coded_contact(self) -> None:
        self.assertEqual(
            helper._contact_keys("447700900123"),
            ["+447700900123", "447700900123", "7700900123"],
        )
        contacts = {"+447700900123": "Alice", "7700900123": "Other"}
        self.assertEqual(helper._resolve_contact_name("447700900123", contacts), "")
        allow = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("+447700900123",), blocklist=()
        )
        self.assertFalse(helper.is_read_allowed("447700900123", "", allow))

    def test_contacts_lookup_keeps_non_nanp_bare_key_separate(self) -> None:
        contacts = {"2120123456": "Karim", "+2120123456": "Karim"}
        policy = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=())
        with mock.patch.object(helper, "bridge_role", return_value="assistant"):
            result = helper.action_contacts_lookup({"name": "karim"}, None, contacts, policy)
        self.assertEqual(
            result["matches"],
            [
                {"name": "Karim", "phone_last10": "2120123456"},
                {"name": "Karim", "phone_last10": "2120123456", "phone": "+2120123456"},
            ],
        )

    def test_opaque_blocklist_ids_never_block_phones_by_digits(self) -> None:
        urn = "urn:biz:12345678-1234-1234-1234-123456789012"
        policy = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(urn,))
        self.assertFalse(helper.is_read_allowed(urn, "", policy))
        self.assertTrue(helper.is_read_allowed("+13456789012", "", policy))
        self.assertTrue(helper.is_read_allowed("+12345678901", "", policy))
        email = helper.PrivacyPolicy(
            mode="blocklist", allowlist=(), blocklist=("5552234567@example.com",)
        )
        self.assertFalse(helper.is_read_allowed("5552234567@example.com", "", email))
        self.assertTrue(helper.is_read_allowed("+15552234567", "", email))
        for opaque in (
            "12345678-1234-1234-1234-123456789012",
            "thread 12345678-1234-1234-1234-123456789012",
            "1234567890abcdef1234",
            "urn:biz:abc-13456789012",
            "abcdef1234567890",
            "ABCDEF1234567890",
            "0x1234567890",
            "5552234567@example.com",
            "Bob <5552234567@example.com>",
        ):
            p = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(opaque,))
            self.assertFalse(helper.is_read_allowed(opaque, "", p), opaque)
            self.assertTrue(helper.is_read_allowed("+13456789012", "", p), opaque)
            self.assertTrue(helper.is_read_allowed("+11234567890", "", p), opaque)
            self.assertTrue(helper.is_read_allowed("+15552234567", "", p), opaque)
        bob = helper.PrivacyPolicy(
            mode="blocklist", allowlist=(), blocklist=("Bob: +1 555 223 4567",)
        )
        self.assertTrue(helper.is_read_allowed("5552234567@example.com", "", bob))
        self.assertTrue(helper.is_read_allowed("chat5552234567", "", bob))
        for entry in (
            "(555) 223-4567 - Bob",
            "tel:+15552234567 Bob",
            "Bob: +1 555 223 4567",
            "Bob +1 555 223 4567",
            "iMessage;-;+15552234567",
            "<+15552234567>",
            '"+15552234567"',
            "Bob: tel:+15552234567",
            "Bob:5552234567",
            "phone:555-223-4567",
            "Bob-555-223-4567",
            "Bob_5552234567",
            "+1 555 223 4567 (bob@work)",
            "bob@work.example +1 555 223 4567",
            "bob@work.example:+15552234567",
            "bob@work.example;+15552234567",
            "bob@work.example,+1 555 223 4567",
            "Chatfield: +1 555 223 4567",
            "Bob: +1 555 223 4567x123",
            "Bob5552234567",
            "5552234567Bob",
            "Bob+15552234567",
            "Bob555-223-4567",
            "555-223-4567Bob",
            "Bob+1-555-223-4567",
            "Bob(555) 223-4567",
            "Bob00 1 555 223 4567",
            "Dad5552234567",
            "Abe555-223-4567",
            "dad5552234567",
            "Bob: +1 555 223 4567 ext123",
            "Bob: +1 555 223 4567 ext. 9",
            "+1 555 223 4567 x12 (Bob)",
            "chat with Bob: +1 555 223 4567",
        ):
            p = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertFalse(helper.is_read_allowed("+15552234567", "", p), entry)

    def test_non_phone_queries_never_become_phone_filters(self) -> None:
        urn = "urn:uuid:12345678-1234-1234-1234-123456789012"
        self.assertEqual(helper.resolve_chat_filter(urn, {}), urn)
        self.assertFalse(helper.chat_filter_matches("+13456789012", "", urn))
        contacts = {"+15552234567": "Desk 4155552671 Lobby"}
        self.assertEqual(
            helper.resolve_chat_filter("Desk 4155552671", contacts), "+15552234567"
        )
        self.assertEqual(helper.resolve_chat_filter("(415) 555-2671", {}), "4155552671")
        self.assertEqual(helper.resolve_chat_filter("+44 7700 900123", {}), "+447700900123")

    def test_short_plus_query_never_matches_unqualified_handles(self) -> None:
        for handle in ("262966", "262966(smsfp)", "11912345678", "0123456"):
            self.assertFalse(helper.chat_filter_matches(handle, "", "+123"), handle)
        self.assertTrue(helper.chat_filter_matches("+123", "", "+123"))
        self.assertFalse(helper.chat_filter_matches("+1234", "", "+123"))
        self.assertTrue(helper.chat_filter_matches("+12345", "", "+12345"))
        self.assertFalse(helper.chat_filter_matches("+4412345", "", "+12345"))

    def test_annotated_blocklist_entries_with_trunk_zero_block(self) -> None:
        for entry, handle in (
            ("Bob: +49 (0)30 1234567", "+49301234567"),
            ("Bob: 0049 (0)30 1234567", "+49301234567"),
            ("Bob:+49(0)30 123456", "+4930123456"),
            ("Ann - +44 (0)20 7946 0958", "+442079460958"),
            ("Bob: +298 (0)123456", "+298123456"),
        ):
            p = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertFalse(helper.is_read_allowed(handle, "", p), entry)
            self.assertFalse(helper.is_contact_visible(handle, p), entry)

    def test_trunk_zero_kept_unless_after_real_country_code(self) -> None:
        self.assertEqual(helper._phone_digits("+442 (0)7946 0958"), "442079460958")
        self.assertEqual(helper._phone_digits("+44 (0)20 7946 0958"), "442079460958")
        self.assertEqual(helper._phone_digits("+353 (0)1 234 5678"), "35312345678")
        self.assertEqual(helper._phone_digits("+49 (0)30 123456"), "4930123456")
        allow = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("+442 (0)7946 0958",), blocklist=()
        )
        self.assertFalse(helper.is_read_allowed("+4427946095", "", allow))
        self.assertTrue(helper.is_read_allowed("+442079460958", "", allow))

    def test_bare_ambiguous_allowlist_entries_never_match_by_text(self) -> None:
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("11912345678",), blocklist=())
        self.assertFalse(helper.is_read_allowed("11912345678", "11912345678", allow))
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("262966",), blocklist=())
        self.assertTrue(helper.is_read_allowed("262966", "262966", allow))
        for entry in ("81234567", "8123 4567", "1234567", "081234567", "tel:81234567"):
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
            for handle in (entry, "81234567", "+6581234567"):
                self.assertFalse(helper.is_read_allowed(handle, handle, allow), (entry, handle))
            self.assertEqual(helper.filter_contacts({"81234567": "Wei"}, allow), {}, entry)
        for code in ("12345", "262966"):
            allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(code,), blocklist=())
            self.assertTrue(helper.is_read_allowed(code, code, allow), code)
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("81234567",))
        self.assertFalse(helper.is_read_allowed("81234567", "81234567", block))

    def test_short_double_zero_allowlist_shows_contact(self) -> None:
        key = helper._normalize_handle("0067712345")
        self.assertEqual(key, "+67712345")
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("0067712345",), blocklist=())
        self.assertEqual(helper.filter_contacts({key: "Solomon"}, allow), {key: "Solomon"})

    def test_short_code_history_queries(self) -> None:
        f = helper.resolve_chat_filter("262966", {})
        for handle in ("262966", "262966(smsfp)"):
            self.assertTrue(helper.chat_filter_matches(handle, handle, f), handle)
        self.assertFalse(helper.chat_filter_matches("262966@example.com", "", f))
        self.assertFalse(helper.chat_filter_matches("chat262966", "", f))

    def test_country_coded_contacts_match_allowlist_by_e164(self) -> None:
        uk = helper._normalize_handle("+44 555 123 4567")
        us = helper._normalize_handle("+1 (555) 765-4321")
        self.assertEqual((uk, us), ("+445551234567", "+15557654321"))
        contacts = {uk: "UK Friend", us: "US Friend", "5551234567": "Bare Bob"}
        allow = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("+15551234567", "555-765-4321"), blocklist=()
        )
        self.assertEqual(
            helper.filter_contacts(contacts, allow),
            {us: "US Friend", "5551234567": "Bare Bob"},
        )
        self.assertEqual(helper.lookup_name("+445551234567", "", contacts), "UK Friend")
        self.assertEqual(helper.lookup_name("+15551234567", "", contacts), "Bare Bob")
        self.assertEqual(helper.lookup_name("+15557654321", "", contacts), "US Friend")
        self.assertEqual(helper._resolve_contact_name("+15557654321", contacts), "US Friend")
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+15551234567",))
        self.assertNotIn(uk, helper.filter_contacts(contacts, block))

    def test_contacts_lookup_keeps_last10_field(self) -> None:
        contacts = {"+447700900123": "Ann UK", "+298123456": "Ann FO", "4155551234": "Ann US"}
        policy = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=())
        with mock.patch.object(helper, "bridge_role", return_value="assistant"):
            result = helper.action_contacts_lookup({"name": "ann"}, None, contacts, policy)
        self.assertEqual(
            result["matches"],
            [
                {"name": "Ann UK", "phone_last10": "7700900123", "phone": "+447700900123"},
                {"name": "Ann FO", "phone_last10": "298123456", "phone": "+298123456"},
                {"name": "Ann US", "phone_last10": "4155551234"},
            ],
        )

    def test_bare_nanp_handles_find_plus_one_contacts(self) -> None:
        contacts = {"+14155552671": "Alice"}
        for handle in ("4155552671", "(415) 555-2671", "14155552671", "+14155552671"):
            self.assertEqual(helper.lookup_name(handle, "", contacts), "Alice", handle)
            self.assertEqual(helper._resolve_contact_name(handle, contacts), "Alice", handle)

    def test_annotated_allowlist_entry_does_not_show_contact(self) -> None:
        allow = helper.PrivacyPolicy(
            mode="allowlist", allowlist=("4155552671 (Alice Smith)",), blocklist=()
        )
        self.assertFalse(helper.is_read_allowed("+14155552671", "+14155552671", allow))
        self.assertEqual(helper.filter_contacts({"4155552671": "Alice"}, allow), {})
        block = helper.PrivacyPolicy(
            mode="blocklist", allowlist=(), blocklist=("4155552671 (Alice Smith)",)
        )
        self.assertEqual(helper.filter_contacts({"4155552671": "Alice"}, block), {})

    def test_contacts_lookup_dedupes_plus_one_duplicates(self) -> None:
        contacts = {
            "5552234567": "Bob",
            "+15552234567": "Bob",
            "+445552234567": "Bob UK",
            "+335552234567": "Bob",
        }
        policy = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=())
        with mock.patch.object(helper, "bridge_role", return_value="assistant"):
            result = helper.action_contacts_lookup({"name": "bob"}, None, contacts, policy)
        self.assertEqual(
            result["matches"],
            [
                {"name": "Bob", "phone_last10": "5552234567", "phone": "+15552234567"},
                {"name": "Bob UK", "phone_last10": "5552234567", "phone": "+445552234567"},
                {"name": "Bob", "phone_last10": "5552234567", "phone": "+335552234567"},
            ],
        )
        self.assertEqual(result["match_count"], 3)

    def test_trunk_zero_only_after_country_code(self) -> None:
        self.assertEqual(helper._phone_digits("+1555123(0)567"), "15551230567")
        self.assertEqual(helper._phone_digits("+44 (0)20 7946 0958"), "442079460958")
        self.assertEqual(helper._phone_digits("(+44) (0)20 7946 0958"), "442079460958")
        self.assertEqual(helper._phone_digits("+44/(0)20/7946/0958"), "442079460958")
        self.assertEqual(helper._phone_digits("+44 / (0)20 7946 0958"), "442079460958")
        self.assertEqual(helper._phone_digits("+4420 (0)7946 0958"), "4420079460958")
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+15551230567",))
        self.assertTrue(helper.is_blocked("+1555123(0)567", "", block))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+1555123(0)567",))
        self.assertTrue(helper.is_blocked("+15551230567", "", block))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+4420 (0)7946 0958",))
        self.assertTrue(helper.is_blocked("+4420079460958", "", block))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+33 (0)6 12 34 56 78",))
        self.assertTrue(helper.is_blocked("+330612345678", "", block))
        self.assertTrue(helper.is_blocked("+33612345678", "", block))

    def test_plus_prefixed_email_has_one_contact_key(self) -> None:
        self.assertEqual(helper._contact_keys("+alex@example.com"), ["+alex@example.com"])
        self.assertEqual(helper.lookup_name("+alex@example.com", "", {"xample.com": "X"}), "")

    def test_group_id_query_beats_contact_name_substring(self) -> None:
        contacts = {"5551234567": "Chatabcdef Smith", "7700900123": "Ann Chatfield"}
        self.assertEqual(helper.resolve_chat_filter("chatABC", contacts), "chatABC")
        self.assertEqual(helper.resolve_chat_filter("chatAB1", contacts), "chatAB1")
        self.assertEqual(helper.resolve_chat_filter("Chatfield", contacts), "7700900123")

    def test_annotated_short_international_blocklist_entry(self) -> None:
        for entry in ("+298 123456 - Bob", "00298 123456 (Bob)", "+298123456 work"):
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertTrue(helper.is_blocked("+298123456", "", block), entry)
            self.assertFalse(helper.is_blocked("298123456@example.com", "", block), entry)
            self.assertFalse(helper.is_blocked("chat298123456", "", block), entry)

    def test_numeric_query_skips_contact_names(self) -> None:
        contacts = {"5551234567": "Support 262966"}
        self.assertEqual(helper.resolve_chat_filter("262966", contacts), "262966")
        self.assertEqual(helper.resolve_chat_filter("555-123", contacts), "555-123")
        f = helper.resolve_chat_filter("+12345", {"5551234567": "Ext 12345"})
        self.assertTrue(helper.chat_filter_matches("+12345", "", f))
        self.assertFalse(helper.chat_filter_matches("+4412345", "", f))
        f = helper.resolve_chat_filter("262966", contacts)
        self.assertTrue(helper.chat_filter_matches("262966(smsfp)", "", f))
        self.assertFalse(helper.chat_filter_matches("+15551234567", "", f))
        self.assertEqual(helper.resolve_chat_filter("Support", contacts), "5551234567")

    def test_annotated_blocklist_entries_fail_closed(self) -> None:
        evil = "5551234567@evil.example"
        for entry in ("+1 555 123 4567 (Bob)", "555-123-4567 work", "+15551234567,"):
            block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=(entry,))
            self.assertFalse(helper.is_read_allowed("+15551234567", "", block), entry)
            self.assertTrue(helper.is_read_allowed(evil, evil, block), entry)
            self.assertTrue(helper.is_read_allowed("chat5551234567", "", block), entry)
            if not entry.endswith(")"):
                allow = helper.PrivacyPolicy(mode="allowlist", allowlist=(entry,), blocklist=())
                self.assertFalse(helper.is_read_allowed("+15551234567", "", allow), entry)
        group = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("chat5551234567",))
        self.assertTrue(helper.is_read_allowed("+15551234567", "", group))

    def test_short_international_numbers_are_phones(self) -> None:
        faroe = "+298123456"
        lookalikes = ("298123456@evil.example", "chat298123456", "+1298123456")
        allow = helper.PrivacyPolicy(mode="allowlist", allowlist=("+298 123456",), blocklist=())
        self.assertTrue(helper.is_read_allowed(faroe, faroe, allow))
        block = helper.PrivacyPolicy(mode="blocklist", allowlist=(), blocklist=("+298 123456",))
        self.assertFalse(helper.is_read_allowed(faroe, faroe, block))
        f = helper.resolve_chat_filter("+298 123456", {})
        self.assertTrue(helper.chat_filter_matches(faroe, faroe, f))
        for other in lookalikes:
            self.assertFalse(helper.is_read_allowed(other, other, allow), other)
            self.assertTrue(helper.is_read_allowed(other, other, block), other)
            self.assertFalse(helper.chat_filter_matches(other, other, f), other)

    def test_disallowed_contact_metadata_is_not_resolved(self) -> None:
        policy = helper.PrivacyPolicy(mode="allowlist", allowlist=(), blocklist=())
        contacts = {"alice@example.com": "Alice Example"}
        self.assertEqual(helper.filter_contacts(contacts, policy), {})

        with mock.patch.object(helper, "mint_send_nonce", return_value="nonce"):
            preview = helper.action_send_preview(
                {"to": "alice@example.com", "text": "hello"},
                None,
                contacts,
                policy,
            )
        self.assertEqual(preview["preview"]["resolved_name"], "")

    def test_root_policy_requirement_rejects_user_owned_allowlist(self) -> None:
        with tempfile.TemporaryDirectory(prefix="grokbot-policy-test-") as td:
            allowlist = Path(td) / "allowed.txt"
            allowlist.write_text("+14155551234\n")
            with mock.patch.dict(
                os.environ,
                {
                    "COWORK_IMESSAGE_READ_POLICY": "allowlist",
                    "COWORK_IMESSAGE_REQUIRE_ROOT_POLICY": "1",
                },
            ), mock.patch.object(helper, "ALLOWLIST_PATH", allowlist), mock.patch.object(
                helper, "BLOCKLIST_PATH", Path(td) / "missing-blocklist"
            ), mock.patch.object(helper, "log"):
                policy = helper.load_privacy_policy()

        self.assertEqual(policy.mode, "allowlist")
        self.assertEqual(policy.allowlist, ())
        self.assertFalse(helper.is_read_allowed("+14155551234", "+14155551234", policy))


@unittest.skipUnless(shutil.which("clang"), "clang is required")
class WrapperValidationTests(unittest.TestCase):
    def test_product_path_derivations_use_checked_formatter(self) -> None:
        source = (REPO_ROOT / "bin" / "imessage_helper.c").read_text()

        self.assertIn("static int format_path", source)
        self.assertIn("bundle_st.st_uid != bundle_owner", source)
        for raw_target in (
            "snprintf(bridge_root",
            "snprintf(policy_dir",
            "snprintf(helper_py",
            "snprintf(send_gate_py",
            "snprintf(confirm_helper",
            "snprintf(python_interp",
            "snprintf(info_plist",
        ):
            self.assertNotIn(raw_target, source)

    @unittest.skipUnless(sys.platform == "darwin", "product bundle runtime is macOS-only")
    @unittest.skipUnless(shutil.which("codesign"), "codesign is required")
    def test_product_validate_only_escapes_json_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="grokbot-json-path-test-") as td:
            root = Path(td)
            bundle = root / 'Test "Bridge\\App.app'
            macos = bundle / "Contents" / "MacOS"
            helpers = bundle / "Contents" / "Helpers"
            core_bin = bundle / "Contents" / "Resources" / "core" / "bin"
            framework = bundle / "Contents" / "Frameworks" / "Python.framework"
            python_bin = framework / "Versions" / "A"
            framework_resources = python_bin / "Resources"
            macos.mkdir(parents=True)
            helpers.mkdir(parents=True)
            core_bin.mkdir(parents=True)
            framework_resources.mkdir(parents=True)
            (bundle / "Contents" / "Info.plist").write_text(
                "<plist><dict>"
                "<key>CFBundleExecutable</key><string>TestApp</string>"
                "<key>CFBundleIdentifier</key><string>com.test.bridgepro</string>"
                "</dict></plist>"
            )
            (bundle / "Contents" / "Resources" / "AppIcon.icns").write_text("test icon\n")
            (core_bin / "helper.py").write_text("# helper\n")
            (core_bin / "send_gate.py").write_text("# send gate\n")
            confirmation = helpers / "imessage-confirm"
            python = python_bin / "Python"
            wrapper = helpers / "test-helper"
            app_source = root / "test_app.c"
            confirm_source = root / "confirm.c"
            python_source = root / "python.c"
            app_source.write_text("int main(void) { return 0; }\n")
            confirm_source.write_text("int main(void) { return 0; }\n")
            python_source.write_text("int main(void) { return 0; }\n")
            for output, source in (
                (macos / "TestApp", app_source),
                (confirmation, confirm_source),
                (python, python_source),
            ):
                compiled = subprocess.run(
                    ["clang", "-Wall", "-Wextra", "-Werror", "-O2", "-o", str(output), str(source)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(compiled.returncode, 0, compiled.stderr)
            (framework_resources / "Info.plist").write_text(
                "<plist><dict>"
                "<key>CFBundleExecutable</key><string>Python</string>"
                "<key>CFBundleIdentifier</key><string>org.python.python</string>"
                "<key>CFBundlePackageType</key><string>FMWK</string>"
                "</dict></plist>"
            )
            (framework / "Versions" / "Current").symlink_to("A")
            (framework / "Python").symlink_to("Versions/Current/Python")
            (framework / "Resources").symlink_to("Versions/Current/Resources")
            for target, identifier in (
                (framework, "org.python.python"),
                (confirmation, "com.test.bridgepro.confirm"),
            ):
                signed = subprocess.run(
                    ["codesign", "--force", "--sign", "-", "--identifier", identifier, str(target)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(signed.returncode, 0, signed.stderr)

            compile_result = subprocess.run(
                [
                    "clang",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-DIMESSAGE_PRODUCT_BUILD=1",
                    '-DAPP_SUPPORT_DIRNAME="TestBridgePro"',
                    '-DPYTHON_RELPATH="Versions/A/Python"',
                    '-DIMESSAGE_BUNDLE_ID="com.test.bridgepro"',
                    '-DIMESSAGE_CONFIRM_BUNDLE_ID="com.test.bridgepro.confirm"',
                    '-DIMESSAGE_PYTHON_BUNDLE_ID="org.python.python"',
                    '-DIMESSAGE_TEAM_ID="TESTTEAMID"',
                    '-DIMESSAGE_BUNDLE_REQUIREMENT="identifier \\"com.test.bridgepro\\""',
                    '-DIMESSAGE_CONFIRM_REQUIREMENT="identifier \\"com.test.bridgepro.confirm\\""',
                    '-DIMESSAGE_PYTHON_REQUIREMENT="identifier \\"org.python.python\\""',
                    '-DHELPER_DISPLAY_NAME="test-helper"',
                    "-o",
                    str(wrapper),
                    str(REPO_ROOT / "bin" / "imessage_helper.c"),
                    "-framework",
                    "Security",
                    "-framework",
                    "CoreFoundation",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(compile_result.returncode, 0, compile_result.stderr)
            signed = subprocess.run(
                ["codesign", "--force", "--sign", "-", "--identifier", "com.test.bridgepro", str(bundle)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(signed.returncode, 0, signed.stderr)

            if subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0:
                self.skipTest("root-owned product bundle needs passwordless sudo")
            owned = subprocess.run(
                ["sudo", "-n", "mktemp", "-d", "/private/tmp/json-path.XXXXXX"],
                capture_output=True, text=True, check=True,
            ).stdout.strip()
            self.addCleanup(subprocess.run, ["sudo", "-n", "rm", "-rf", owned])
            for command in (["chmod", "755", owned], ["ditto", str(bundle), f"{owned}/{bundle.name}"],
                            ["chown", "-R", "root:wheel", owned], ["chmod", "-R", "go-w", owned]):
                subprocess.run(["sudo", "-n", *command], check=True)
            bundle = Path(owned) / bundle.name
            core_bin = bundle / "Contents" / "Resources" / "core" / "bin"
            wrapper = bundle / "Contents" / "Helpers" / "test-helper"
            result = subprocess.run(
                [str(wrapper), "--product", "openai", "--validate-only"],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(
            payload["helper_py"],
            os.path.realpath(core_bin / "helper.py"),
        )
        self.assertIn('Test "Bridge\\App.app', payload["helper_py"])

    def test_wrapper_validates_every_loaded_component(self) -> None:
        with tempfile.TemporaryDirectory(prefix="grokbot-wrapper-test-") as td:
            root = Path(td)
            helper_script = root / "helper.py"
            send_gate = root / "send_gate.py"
            confirmation = root / "confirm"
            wrapper = root / "wrapper"
            helper_script.write_text(
                "import os\n"
                "print(os.environ['IMESSAGE_BRIDGE_DIR'])\n"
                "print(os.environ['COWORK_IMESSAGE_BRIDGE_DIR'])\n"
                "print(os.environ['COWORK_IMESSAGE_READ_ALLOWLIST'])\n"
            )
            send_gate.write_text("# trusted fixture\n")
            confirmation.write_text("#!/bin/sh\nexit 0\n")
            helper_script.chmod(0o500)
            send_gate.chmod(0o500)
            confirmation.chmod(0o700)

            compile_result = subprocess.run(
                [
                    "clang",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    f'-DHELPER_SCRIPT="{helper_script}"',
                    f'-DSEND_GATE_SCRIPT="{send_gate}"',
                    f'-DCONFIRM_HELPER="{confirmation}"',
                    f'-DBRIDGE_ROOT="{root / "bridge"}"',
                    f'-DPYTHON_INTERPRETER="{sys.executable}"',
                    "-o",
                    str(wrapper),
                    str(REPO_ROOT / "bin" / "imessage_helper.c"),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(compile_result.returncode, 0, compile_result.stderr)

            healthy = subprocess.run([str(wrapper)], capture_output=True, text=True, check=False)
            self.assertEqual(healthy.returncode, 0, healthy.stderr)
            self.assertEqual(
                healthy.stdout.splitlines(),
                [
                    str(root / "bridge"),  # IMESSAGE_BRIDGE_DIR
                    str(root / "bridge"),  # COWORK_IMESSAGE_BRIDGE_DIR
                    str(root / "bridge" / "contacts" / "allowed_chats.txt"),  # COWORK_IMESSAGE_READ_ALLOWLIST
                ],
            )

            send_gate.chmod(0o520)
            writable = subprocess.run([str(wrapper)], capture_output=True, text=True, check=False)
            self.assertEqual(writable.returncode, 5)
            self.assertIn("group/world writable", writable.stderr)

            send_gate.unlink()
            send_gate.symlink_to(helper_script)
            symlinked = subprocess.run([str(wrapper)], capture_output=True, text=True, check=False)
            self.assertEqual(symlinked.returncode, 3)
            self.assertIn("not a regular file", symlinked.stderr)


class HardenedInstallerTests(unittest.TestCase):
    def test_installer_bakes_root_owned_code_and_allowlist_requirements(self) -> None:
        script = (REPO_ROOT / "install-hardened.sh").read_text()
        self.assertIn('-DEXPECTED_CODE_UID=0', script)
        self.assertIn('-DREQUIRE_ROOT_POLICY=1', script)
        self.assertIn("-o root -g wheel", script)
        self.assertIn('READ_POLICY_MODE=\'"allowlist"\'', script)
        self.assertIn('USER_ROOT="$PRODUCT_ROOT/users/$UID"', script)

    def test_runtime_privacy_files_are_gitignored(self) -> None:
        entries = (REPO_ROOT / ".gitignore").read_text().splitlines()
        self.assertIn("contacts/allowed_chats.txt", entries)
        self.assertIn("contacts/read_policy.txt", entries)

    def test_installers_preflight_existing_runtime_paths(self) -> None:
        for name in ("install.sh", "install-hardened.sh"):
            script = (REPO_ROOT / name).read_text()
            self.assertIn("require_safe_runtime_entry", script, name)
            self.assertIn('[[ -L "$path" ]]', script, name)

    def test_allowlist_tool_has_fixed_per_user_destination_and_validation(self) -> None:
        path = configure_allowlist.allowlist_path()
        self.assertEqual(path.name, "allowed_chats.txt")
        self.assertEqual(path.parent.parent.name, str(os.getuid()))
        self.assertEqual(
            configure_allowlist.validate_entry("alice@example.com"),
            "alice@example.com",
        )
        for value in ("+298 123456", "555 223 4567", "1 (555) 223-4567", "0055 11 91234 5678"):
            self.assertEqual(configure_allowlist.validate_entry(value), value)
        for value in (
            "Alice Example", "bad@address", "chat id", "1234", "x\nroot", "298123456", "+12345",
            "11 91234 5678", "07700 900123", "0123456789",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                configure_allowlist.validate_entry(value)

    def test_allowlist_tool_removes_legacy_entries(self) -> None:
        installed = []
        with mock.patch.object(
            configure_allowlist, "read_entries", return_value=["07700 900123", "+15551234567"]
        ), mock.patch.object(
            configure_allowlist, "install_entries", side_effect=lambda p, e: installed.append(e)
        ), mock.patch.object(
            sys, "argv", ["configure_allowlist.py", "remove", "07700 900123"]
        ), mock.patch("builtins.print"):
            self.assertEqual(configure_allowlist.main(), 0)
        self.assertEqual(installed, [["+15551234567"]])

    def test_plist_separates_code_and_runtime_roots(self) -> None:
        template = (REPO_ROOT / "com.jeffhuber.chatgpt-codex-imessage.plist.template").read_text()
        self.assertIn("{{CODE_ROOT}}/bin/chatgpt-codex-imessage-helper", template)
        self.assertIn("{{BRIDGE_ROOT}}/control/requests", template)
        self.assertNotIn("{{INSTALL_ROOT}}", template)

    def _install_with_mocks(self, entries: list[str]) -> mock.Mock:
        path = configure_allowlist.allowlist_path()
        root_dir = os.stat_result((0o40755, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        stats = {path: os.stat_result((0o100600, 0, 0, 1, 0, 0, 0, 0, 0, 0))}
        with mock.patch.object(subprocess, "run") as mock_run, mock.patch.object(
            Path, "lstat", autospec=True, side_effect=lambda p: stats.get(p, root_dir)
        ), mock.patch.object(os, "access", return_value=False), mock.patch(
            "pwd.getpwuid", return_value=mock.Mock(pw_name="alice")
        ), mock.patch("builtins.print"):
            configure_allowlist.install_entries(path, entries)
        return mock_run

    def test_allowlist_install_sends_content_on_stdin_not_a_user_path(self) -> None:
        path = configure_allowlist.allowlist_path()
        mock_run = self._install_with_mocks(["+14155551234", "alice@example.com"])
        commands = [call.args[0] for call in mock_run.call_args_list]
        staging = str(path.parent / ".allowlist-staging")
        self.assertEqual(commands[0][1:4], ["/usr/bin/install", "-d", "-o"])
        self.assertEqual(commands[0][-1], staging)
        self.assertEqual(commands[1][:2], ["/usr/bin/sudo", "/usr/bin/tee"])
        self.assertTrue(commands[1][2].startswith(f"{staging}/{path.name}."))
        sent = mock_run.call_args_list[1].kwargs["input"].decode("utf-8")
        self.assertIn("+14155551234\n", sent)
        self.assertIn("alice@example.com\n", sent)
        self.assertEqual(commands[-1][-2:], [commands[1][2], str(path)])
        user_temp = {tempfile.gettempdir(), os.path.realpath(tempfile.gettempdir())}
        for command in commands:
            for arg in command:
                self.assertFalse(any(arg.startswith(prefix) for prefix in user_temp), arg)

    def test_allowlist_install_rejects_non_matching_line(self) -> None:
        mock_run = self._install_with_mocks(["+14155551234", "../etc/x"])
        sent = mock_run.call_args_list[1].kwargs["input"].decode("utf-8")
        self.assertIn("+14155551234\n", sent)
        self.assertNotIn("../etc/x", sent)

    def test_allowlist_install_refuses_symlinked_ancestor(self) -> None:
        path = configure_allowlist.allowlist_path()
        link = os.stat_result((0o120755, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        root_dir = os.stat_result((0o40755, 0, 0, 1, 0, 0, 0, 0, 0, 0))
        with mock.patch.object(subprocess, "run") as mock_run, mock.patch.object(
            Path, "lstat", autospec=True,
            side_effect=lambda p: link if p == path.parent.parent else root_dir,
        ), mock.patch.object(os, "access", return_value=False), self.assertRaises(RuntimeError):
            configure_allowlist.install_entries(path, ["+14155551234"])
        mock_run.assert_not_called()

    def test_allowlist_install_refuses_user_writable_config_dir(self) -> None:
        path = configure_allowlist.allowlist_path()
        user_dir = os.stat_result((0o40755, 0, 0, 1, os.getuid() or 501, 0, 0, 0, 0, 0))
        with mock.patch.object(subprocess, "run") as mock_run, mock.patch.object(
            Path, "lstat", return_value=user_dir
        ), self.assertRaises(RuntimeError):
            configure_allowlist.install_entries(path, ["+14155551234"])
        mock_run.assert_not_called()

if __name__ == "__main__":
    unittest.main()
