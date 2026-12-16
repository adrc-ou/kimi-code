"""Locally absorbed MCP interface drift, and the three things an absorption may not do.

The reviewed manifest grants nothing -- ``mcp_compatibility.selected_names`` reads the server
configuration -- so absorbing what a server publishes is bookkeeping rather than authorisation. What
is asserted here is mostly the boundary of that claim: identity stays a human statement, a reviewed
dependency cannot be absorbed away, and a re-review retires the local basis at once.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path

from tools import mcp_drift as drift

TOOLS = ("query-docs", "resolve-library-id")
_UNSET = object()
CONFIG = {"url": "https://mcp.context7.com/mcp"}


def fingerprints(letter):
    return {"input_schema_sha256": letter * 64, "output_schema_sha256": None,
            "metadata_sha256": letter * 64}


def contract(reviewed_at="2026-12-01", names=TOOLS):
    return {"reviewed_at": reviewed_at, "auth_profile": "anonymous",
            "catalog_names": list(names), "tools": {name: fingerprints("a") for name in names}}


def observed(names=TOOLS, letter="b", **overrides):
    found = {"auth_profile": "anonymous", "catalog_names": list(names),
             "tools": {name: fingerprints(letter) for name in names}}
    found.update(overrides)
    return found


def detail(**overrides):
    found = {"verdict": "review", "added": [], "removed": [],
             "schema_changed": ["query-docs"], "metadata_changed": ["query-docs"],
             "observed": observed()}
    found.update(overrides)
    return found


class AbsorbableTests(unittest.TestCase):
    def test_a_moved_interface_is_absorbed(self):
        self.assertTrue(drift.absorbable(detail()))

    def test_a_name_appearing_is_absorbed(self):
        # Additions are not capability: what mounts comes from the configuration's enabledTools, so
        # an unlisted new name is inert and a listed one would already have been reviewed.
        wide = detail(added=["new-tool"], schema_changed=[], metadata_changed=[],
                      observed=observed(names=(*TOOLS, "new-tool")))
        self.assertTrue(drift.absorbable(wide))
        self.assertEqual(drift.moved(wide), "+1 catalog name")

    def test_a_vanished_reviewed_dependency_is_not(self):
        # An absorption the loader would refuse is worse than no absorption: this launch passes and
        # the next one fails again, so the fault reappears one launch at a time.
        gone = detail(removed=["resolve-library-id"], schema_changed=[], metadata_changed=[],
                      observed=observed(names=("query-docs",)))
        self.assertTrue(drift.absorbable(gone), "with no reviewed entry there is nothing to lose")
        self.assertFalse(drift.absorbable(gone, contract()))

    def test_first_sight_of_a_hosted_server_is_absorbed(self):
        self.assertTrue(drift.absorbable(detail(verdict="unbaselined", observed=observed())))

    def test_the_verdicts_that_mean_something_else_are_not(self):
        for verdict in ("incompatible", "unverified", "matched", "not_enrolled", "absorbed"):
            with self.subTest(verdict=verdict):
                self.assertFalse(drift.absorbable(detail(verdict=verdict)))

    def test_an_observation_that_cannot_describe_itself_is_not(self):
        for broken in ({"observed": None}, {"observed": {}},
                       detail(observed=observed(auth_profile=None)),
                       detail(observed=observed(tools="not-a-mapping"))):
            with self.subTest(observed=str(broken)):
                self.assertFalse(drift.absorbable({**detail(), **broken}),
                                 "an absorption has to be able to say what it saw")
        # A verdict with no observation attached at all, as an older report or a stubbed worker
        # might carry: there is nothing here to record, so nothing is claimed.
        self.assertFalse(drift.absorbable({"verdict": "review"}))


class BasisTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "mcp-drift.json"

    def absorb(self, reviewed=_UNSET, **overrides):
        reviewed = contract() if reviewed is _UNSET else reviewed
        document = drift.empty()
        sentence = drift.record(document, "context7", reviewed, detail(**overrides),
                               {"context7": CONFIG}, when="2026-12-16T00:00:00+00:00")
        return document, sentence

    def test_the_basis_is_what_the_server_publishes(self):
        reviewed = contract()
        document, sentence = self.absorb()
        basis = drift.applied(reviewed, document["servers"]["context7"])
        self.assertEqual(basis["tools"]["query-docs"], fingerprints("b"))
        self.assertEqual(basis["auth_profile"], "anonymous")
        # The description of a tool whose schema also moved is not counted twice.
        self.assertEqual(sentence, "query-docs input schema")
        self.assertEqual(reviewed["tools"]["query-docs"], fingerprints("a"),
                         "the reviewed entry is never mutated")

    def test_an_added_name_widens_the_basis_but_grants_nothing(self):
        document, _sentence = self.absorb(added=["new-tool"], schema_changed=[],
                                          metadata_changed=[],
                                          observed=observed(names=(*TOOLS, "new-tool")))
        basis = drift.applied(contract(), document["servers"]["context7"])
        self.assertIn("new-tool", basis["tools"])

    def test_enrollment_records_that_it_was_the_first_sight(self):
        document, sentence = self.absorb(reviewed=None, verdict="unbaselined",
                                         schema_changed=[], metadata_changed=[])
        entry = document["servers"]["context7"]
        self.assertIsNone(entry["reviewed_at"], "there was no reviewed entry to be about")
        self.assertEqual(entry["anchor"], drift.NO_BASELINE + "anonymous")
        self.assertTrue(sentence.startswith("first observation"))
        self.assertEqual(drift.applied(None, entry)["tools"]["query-docs"], fingerprints("b"))

    def test_no_basis_means_the_reviewed_entry_stands(self):
        reviewed = contract()
        self.assertEqual(drift.applied(reviewed, None), reviewed)

    def test_a_record_survives_the_file_and_applies_next_time(self):
        reviewed = contract()
        document, _ = self.absorb()
        drift.save(self.path, document)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        loaded = drift.load(self.path, {"context7": reviewed}, {"context7": CONFIG})
        self.assertEqual(drift.applied(reviewed, loaded["context7"])["tools"]["query-docs"],
                         fingerprints("b"))

    def test_re_absorbing_the_same_server_replaces_the_record(self):
        document, _ = self.absorb()
        drift.record(document, "context7", contract(), detail(), {"context7": CONFIG},
                     when="2027-01-04T00:00:00+00:00")
        self.assertEqual(len(document["servers"]), 1)
        self.assertEqual(
            document["servers"]["context7"]["absorbed_at"], "2027-01-04T00:00:00+00:00",
            "a re-absorption is one event, not two generations")


class RefusalTests(unittest.TestCase):
    """What an absorption may never quietly do, tested through the loader that has to enforce it."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / "mcp-drift.json"
        self.reviewed = contract()
        self.servers = {"context7": CONFIG}

    def stored(self, **changes):
        document = drift.empty()
        drift.record(document, "context7", self.reviewed, detail(), self.servers)
        document["servers"]["context7"].update(changes)
        drift.save(self.path, document)
        return document["servers"]["context7"]

    def test_re_reviewing_the_baseline_invalidates_the_absorption(self):
        entry = self.stored()
        self.assertEqual(
            drift.load(self.path, {"context7": self.reviewed}, self.servers), {"context7": entry},
            "the record applies while the manifest is unchanged")
        self.assertEqual(drift.load(self.path, {"context7": contract(reviewed_at="2027-02-01")},
                                    self.servers), {},
                         "a human re-review wins over an older observation immediately")

    def test_a_basis_cannot_change_the_declared_identity(self):
        self.stored(auth_profile="configured-bearer")
        self.assertEqual(drift.load(self.path, {"context7": self.reviewed}, self.servers), {},
                         "identity comes from the configuration, never from an observation")

    def test_a_basis_cannot_retire_a_reviewed_dependency(self):
        # Upstream renaming a tool is an unmet dependency, not staleness. Letting the record drop
        # the reviewed name would hide it behind a PASS.
        self.stored(tools={"query-docs": fingerprints("b")}, catalog_names=["query-docs"])
        self.assertEqual(drift.load(self.path, {"context7": self.reviewed}, self.servers), {})

    def test_a_reviewed_dependency_may_stay_while_names_are_added(self):
        extra = dict(self.reviewed["tools"])
        extra["new-tool"] = fingerprints("b")
        self.stored(tools=extra, catalog_names=[*TOOLS, "new-tool"])
        self.assertEqual(len(drift.load(self.path, {"context7": self.reviewed}, self.servers)), 1)

    def test_unusable_records_are_dropped_rather_than_honoured(self):
        reviewed = self.reviewed
        cases = {
            "absent": None,
            "not json": "nonsense",
            "wrong version": json.dumps({"schema_version": 2, "servers": {}}),
            "servers not a mapping": json.dumps({"schema_version": 1, "servers": []}),
            "not a digest": json.dumps({"schema_version": 1, "servers": {
                "context7": {"anchor": drift.anchor(reviewed), "auth_profile": "anonymous",
                             "catalog_names": list(TOOLS),
                             "tools": {name: {"input_schema_sha256": "../etc",
                                              "output_schema_sha256": None,
                                              "metadata_sha256": "b" * 64} for name in TOOLS}}}}),
            "tools absent from the catalog": json.dumps({"schema_version": 1, "servers": {
                "context7": {"anchor": drift.anchor(reviewed), "auth_profile": "anonymous",
                             "catalog_names": [],
                             "tools": {name: fingerprints("b") for name in TOOLS}}}}),
        }
        for label, content in cases.items():
            with self.subTest(label):
                if content is None:
                    self.path.unlink(missing_ok=True)
                else:
                    self.path.write_text(content, encoding="utf-8")
                self.assertEqual(drift.load(self.path, {"context7": reviewed}, self.servers), {})

    def test_a_symlinked_record_is_refused(self):
        reviewed = self.reviewed
        document = drift.empty()
        drift.record(document, "context7", reviewed, detail(), self.servers)
        real = Path(self.temporary.name) / "real.json"
        drift.save(real, document)
        self.assertEqual(len(drift.load(real, {"context7": reviewed}, self.servers)), 1,
                         "the same content is usable when it is not behind a link")
        link = Path(self.temporary.name) / "link.json"
        os.symlink(real, link)
        self.assertEqual(drift.load(link, {"context7": reviewed}, self.servers), {})

    def test_an_oversized_record_is_dropped(self):
        self.path.write_text(json.dumps(
            {"schema_version": 1, "servers": {f"s{i}": fingerprints("a") for i in range(9000)}}),
            encoding="utf-8")
        self.assertEqual(drift.load(self.path, {}, {}), {})

    def test_a_moved_fingerprint_sentence_lists_everything_that_moved(self):
        self.assertEqual(
            drift.moved(detail(schema_changed=list(TOOLS), metadata_changed=list(TOOLS))),
            "query-docs resolve-library-id input schemas")
        self.assertEqual(drift.moved(detail(schema_changed=[], metadata_changed=list(TOOLS))),
                         "2 tool descriptions")
        self.assertEqual(drift.moved(detail(schema_changed=[], metadata_changed=[], removed=["x"])),
                         "-1 catalog name")
        self.assertEqual(drift.moved(detail(schema_changed=[], metadata_changed=[])),
                         "interface fingerprints")


class SaveAtomicityTests(unittest.TestCase):
    def test_a_failed_write_leaves_the_previous_record_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mcp-drift.json"
            document = {"schema_version": 1, "servers": {"context7": {"anchor": "x"}}}
            drift.save(path, document)
            before = path.read_text()

            def explode(*_args, **_kwargs):
                raise OSError("disk full")

            original = os.replace
            os.replace = explode
            try:
                with self.assertRaises(OSError):
                    drift.save(path, drift.empty())
            finally:
                os.replace = original
            self.assertEqual(path.read_text(), before)
            self.assertEqual([name for name in Path(directory).iterdir()
                              if name.name.startswith(".mcp-drift.")], [],
                             "no temporary file survives the refusal")


if __name__ == "__main__":
    unittest.main()
