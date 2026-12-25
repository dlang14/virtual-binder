"""Tests for the JustTCG backup key: failover on a spent quota or a rejected key, and unchanged behaviour without one. No network.

Run:  python3 -m unittest discover -s tests -v
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from pricing import Condition, JustTcgClient, ProviderError  # noqa: E402
from pricing.justtcg import DAILY, MONTHLY  # noqa: E402
from pricing.net import HttpResult  # noqa: E402
from test_justtcg_rescue import MEW, jc  # noqa: E402

PRIMARY, BACKUP = "PRIMARY-KEY-111", "BACKUP-KEY-222"
FINE = {"data": [dict(MEW)], "_metadata": {"apiDailyRequestsRemaining": 50}}


class KeyedApi:
    """Answers each request by the x-api-key it carries: bad[key] is the (status, code) that key gets, else 200."""

    def __init__(self, bad=None):
        self.bad, self.calls = bad or {}, []

    def __call__(self, url, headers=None, body=None, **kw):
        key = headers["x-api-key"]
        self.calls.append((key, "POST" if body is not None else "GET"))
        if key in self.bad:
            status, code = self.bad[key]
            return HttpResult(status, {"code": code, "error": "x"}, {})
        if body is None:
            return HttpResult(200, FINE, {})
        return HttpResult(200, {"data": [jc(i["tcgplayerId"], "Mew ex", "S", "1", ["Holofoil"]) for i in body], "_metadata": {}}, {})

    def keys(self):
        return [k for k, _ in self.calls]


def client(api, key=PRIMARY, backup=BACKUP, warnings=None):
    return JustTcgClient(key, request=api, pace=0, sleep=lambda s: None, backup_api_key=backup,
                         warn=(warnings if warnings is not None else []).append)


class BackupKey(unittest.TestCase):
    def test_the_backup_is_never_used_while_the_primary_works(self):
        api, warnings = KeyedApi(), []
        c = client(api, warnings=warnings)
        c.fetch([("1", Condition.NM)])
        c.search_cards("Mew ex", "152")
        self.assertEqual(api.keys(), [PRIMARY, PRIMARY])
        self.assertEqual(warnings, [])

    def test_a_spent_quota_on_a_batch_moves_to_the_backup_for_the_rest_of_the_run(self):
        for code in (DAILY, MONTHLY):
            api, warnings = KeyedApi({PRIMARY: (429, code)}), []
            c = client(api, warnings=warnings)
            out = c.fetch([("1", Condition.NM)])
            self.assertTrue(out[("1", Condition.NM)].found)
            c.fetch([("2", Condition.NM)])
            self.assertEqual(api.keys(), [PRIMARY, BACKUP, BACKUP])   # retried at once, then stays on the backup
            self.assertEqual(len(warnings), 1)
            self.assertTrue(warnings[0].startswith("pricing warning:"))
            self.assertIn("JUSTTCG_API_KEY", warnings[0])
            self.assertIn("JUSTTCG_BACKUP_API_KEY", warnings[0])
            self.assertNotIn(PRIMARY + BACKUP, warnings[0])
            for k in (PRIMARY, BACKUP):
                self.assertNotIn(k, warnings[0])
            self.assertEqual(c.requests_made, 3)

    def test_a_spent_quota_on_a_search_moves_to_the_backup(self):
        api, warnings = KeyedApi({PRIMARY: (429, DAILY)}), []
        c = client(api, warnings=warnings)
        hits = c.search_cards("Mew ex", "152")
        self.assertEqual([h.tcgplayer_id for h in hits], ["900152"])
        self.assertEqual(api.calls, [(PRIMARY, "GET"), (BACKUP, "GET")])
        self.assertEqual(len(warnings), 1)

    def test_a_rejected_primary_warns_without_the_key_and_moves_to_the_backup(self):
        for status in (401, 403):
            api, warnings = KeyedApi({PRIMARY: (status, None)}), []
            c = client(api, warnings=warnings)
            self.assertTrue(c.fetch([("1", Condition.NM)])[("1", Condition.NM)].found)
            self.assertEqual(c.search_cards("Mew ex", "152")[0].tcgplayer_id, "900152")
            self.assertEqual(api.keys(), [PRIMARY, BACKUP, BACKUP])
            self.assertEqual(len(warnings), 1)
            self.assertIn(f"HTTP {status}", warnings[0])
            for k in (PRIMARY, BACKUP):
                self.assertNotIn(k, warnings[0])

    def test_both_keys_out_of_requests_stops_cleanly(self):
        api, warnings = KeyedApi({PRIMARY: (429, DAILY), BACKUP: (429, DAILY)}), []
        c = client(api, warnings=warnings)
        err = c.fetch([("1", Condition.NM)])[("1", Condition.NM)]
        self.assertIsInstance(err, ProviderError)
        self.assertIn("daily request limit", str(err))
        self.assertTrue(err.pending)
        self.assertEqual(c.fetch([("2", Condition.NM)])[("2", Condition.NM)].pending, True)
        with self.assertRaises(ProviderError):
            c.search_cards("Mew ex")
        self.assertEqual(api.keys(), [PRIMARY, BACKUP])   # nothing is sent once both are spent
        self.assertEqual(len(warnings), 1)

    def test_both_keys_rejected_warns_for_each_and_stops(self):
        api, warnings = KeyedApi({PRIMARY: (401, None), BACKUP: (401, None)}), []
        c = client(api, warnings=warnings)
        c.fetch([(str(i), Condition.NM) for i in range(45)])
        with self.assertRaises(ProviderError) as e:
            c.search_cards("Mew ex")
        self.assertTrue(e.exception.auth)
        self.assertEqual(api.keys(), [PRIMARY, BACKUP, BACKUP, BACKUP])   # the rejected backup is not retried by later batches
        self.assertEqual(len(warnings), 2)
        self.assertIn("JUSTTCG_BACKUP_API_KEY", warnings[1])
        self.assertNotIn(BACKUP, " ".join(warnings))

    def test_one_key_behaves_as_before(self):
        for backup in (None, "", "  ", PRIMARY):
            api, warnings = KeyedApi({PRIMARY: (429, DAILY)}), []
            c = client(api, backup=backup, warnings=warnings)
            err = c.fetch([("1", Condition.NM)])[("1", Condition.NM)]
            self.assertIn("daily request limit", str(err))
            self.assertEqual((api.keys(), warnings), ([PRIMARY], []))
        api, warnings = KeyedApi({PRIMARY: (401, None)}), []
        client(api, backup=None, warnings=warnings).fetch([("1", Condition.NM)])
        self.assertEqual(len(warnings), 1)
        self.assertIn("JUSTTCG_API_KEY", warnings[0])

    def test_a_backup_alone_works_when_the_primary_is_empty(self):
        for primary in ("", None):
            api = KeyedApi()
            c = client(api, key=primary)
            self.assertTrue(c.fetch([("1", Condition.NM)])[("1", Condition.NM)].found)
            self.assertEqual(api.keys(), [BACKUP])

    def test_a_per_minute_429_does_not_switch_keys(self):
        answers = [HttpResult(429, {"code": "RATE_LIMIT_EXCEEDED"}, {}), HttpResult(200, FINE, {})]
        seen = []
        c = JustTcgClient(PRIMARY, request=lambda url, headers=None, **kw: seen.append(headers["x-api-key"]) or answers.pop(0),
                          pace=0, sleep=lambda s: None, backup_api_key=BACKUP)
        c.search_cards("Mew ex")
        self.assertEqual(seen, [PRIMARY, PRIMARY])


class BackupFirst(unittest.TestCase):
    """prefer_backup (the nightly refresh): backup first, primary only when the backup is missing, out or rejected."""

    def prefer(self, api, key=PRIMARY, backup=BACKUP):
        return JustTcgClient(key, request=api, pace=0, sleep=lambda s: None, backup_api_key=backup, prefer_backup=True,
                             warn=[].append)

    def test_the_backup_goes_first_and_the_primary_is_not_used_while_it_works(self):
        api = KeyedApi()
        c = self.prefer(api)
        c.fetch([("1", Condition.NM)])
        c.search_cards("Mew ex")
        self.assertEqual(api.keys(), [BACKUP, BACKUP])
        self.assertEqual(c.slot, "backup")
        u = c.key_usage()
        self.assertEqual(u["backup"]["requests"], 2)
        self.assertNotIn("primary", u)   # usage stays attributed per key

    def test_a_spent_or_rejected_backup_falls_back_to_the_primary(self):
        for bad in ((429, DAILY), (429, MONTHLY), (401, None)):
            api = KeyedApi({BACKUP: bad})
            self.prefer(api).fetch([("1", Condition.NM)])
            self.assertEqual(api.keys(), [BACKUP, PRIMARY], bad)

    def test_without_a_backup_the_primary_is_used(self):
        for backup in (None, "", PRIMARY):
            api = KeyedApi()
            self.prefer(api, backup=backup).fetch([("1", Condition.NM)])
            self.assertEqual(api.keys(), [PRIMARY])


if __name__ == "__main__":
    unittest.main()
