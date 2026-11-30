"""Unit tests for MK Network Telegram Bot: formatter, no-repeat numbers, live traffic, and cleanup."""

from __future__ import annotations

import os
import tempfile
import time
import unittest

from db import BotDatabase
from formatter import extract_otp, format_otp_group_message, format_user_otp_message


class TestFormatter(unittest.TestCase):
    def test_extract_otp(self) -> None:
        self.assertEqual(extract_otp("G-482913 is your Google verification code."), "G-482913")
        self.assertEqual(extract_otp("Your OTP is 948271."), "948271")
        self.assertIsNone(extract_otp("Hello world"))

    def test_format_otp_group_and_user_inbox(self) -> None:
        payload = {
            "source": "Instagram",
            "number": "2347012346111",
            "range_name": "NIGERIA",
            "message": "395114 is your Instagram code",
        }
        group_text, otp = format_otp_group_message(payload)
        self.assertEqual(otp, "395114")
        self.assertIn("+2347XXXX6111", group_text)
        self.assertIn("Instagram OTP RECEIVED", group_text)

        user_text, user_otp = format_user_otp_message(payload)
        self.assertEqual(user_otp, "395114")
        self.assertIn("+2347012346111", user_text)


class TestDatabaseAndRouting(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        self.tmp.close()
        self.db = BotDatabase(self.tmp.name)

    def tearDown(self) -> None:
        try:
            os.unlink(self.tmp.name)
        except OSError:
            pass

    def test_no_repeat_after_sms_received(self) -> None:
        self.db.upsert_number("258840000001", "MOZAMBIQUE 2950")
        assigned = self.db.assign_number_to_user(111222)
        self.assertIsNotNone(assigned)
        self.assertEqual(assigned["number"], "258840000001")

        self.db.save_message(
            number="258840000001",
            source="Facebook",
            message="123456 is your Facebook code",
            otp="123456",
            received_at="2026-11-24T10:40:50+00:00",
            range_name="MOZAMBIQUE 2950",
        )

        self.db.release_user_number(111222)
        self.assertIsNone(self.db.assign_number_to_user(333444))
        self.assertEqual(self.db.get_stats()["used_numbers"], 1)

    def test_live_traffic_ranking(self) -> None:
        self.db.upsert_number("258840000001", "MOZAMBIQUE 2950")
        self.db.save_message("258840000001", "Facebook", "FB-1111", "1111", "", "MOZAMBIQUE 2950")
        self.db.save_message("258840000001", "Facebook", "FB-2222", "2222", "", "MOZAMBIQUE 2950")
        self.db.save_message("258840000002", "WhatsApp", "WA-3333", "3333", "", "INDONESIA 101")

        fb_traffic = self.db.get_live_traffic(minutes=30, service_filter="Facebook")
        self.assertEqual(len(fb_traffic["rows"]), 1)
        self.assertEqual(fb_traffic["rows"][0]["range_name"], "MOZAMBIQUE 2950")
        self.assertEqual(fb_traffic["rows"][0]["sms_count"], 2)

    def test_auto_remove_unused_numbers(self) -> None:
        self.db.upsert_number("258840000099", "OLD RANGE")
        with self.db._connect() as conn:
            conn.execute("UPDATE numbers SET added_at = ? WHERE number = ?", (int(time.time()) - 7200, "258840000099"))
        removed = self.db.cleanup_unused_numbers(60)
        self.assertEqual(removed, 1)
        self.assertIsNone(self.db.assign_number_to_user(555666))


if __name__ == "__main__":
    unittest.main()
