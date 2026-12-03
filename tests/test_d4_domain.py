"""Stage 7 on real data: the D4 tagger (nych.d4_domain) and its wiring,
with the T.O.T.E-loops lookup, into run_pipeline.

Fixtures are tiny hand-written copies of the two file formats; the real
vocabulary (mg8-model-builder) and database (T.O.T.E-loops) are not bundled.
"""
import gzip
import sqlite3
import tempfile
import unittest
from pathlib import Path

from nych.d4_domain import (D4Tagger, D4Vocabulary, UNRESOLVED, confidence,
                            load_tagger, suffix_match)
from nych.exceptions import DomainExpansionError
from nych.ingest import NaturalLanguageInput
from nych.pipeline import PipelineConfig, run_pipeline

HEADER = "domain\tdomain_title\ttier\tterm\tzipf\ttfidf\n"
ROWS = [
    ("naics:23", "Construction", "novice", "concrete"),
    ("naics:23", "Construction", "intermediate", "roofing"),
    ("naics:23", "Construction", "expert", "poured concrete foundation"),
    ("naics:238", "Specialty Trade Contractors", "novice", "concrete"),
    ("naics:238", "Specialty Trade Contractors", "intermediate", "roofing"),
    ("naics:23811", "Poured Concrete Foundation and Structure Contractors", "novice", "concrete"),
    ("naics:23816", "Roofing Contractors", "intermediate", "roofing"),
    ("naics:31-33", "Manufacturing", "novice", "concrete"),
    ("naics:327", "Nonmetallic Mineral Product Manufacturing", "novice", "concrete"),
    ("naics:54", "Professional, Scientific, and Technical Services", "novice", "software"),
    ("naics:5415", "Computer Systems Design and Related Services", "novice", "software"),
    ("onet:15-1252.00", "Software Developers", "novice", "software"),
    ("onet:15-1253.00", "Software Quality Assurance Analysts and Testers", "intermediate", "unit tests"),
]


def write_vocabulary(directory: Path, gz: bool = True) -> Path:
    body = HEADER + "".join("\t".join(r) + "\t4.0\t1.0\n" for r in ROWS)
    path = directory / ("vocab.tsv.gz" if gz else "vocab.tsv")
    if gz:
        with gzip.open(path, "wt", encoding="utf-8") as f:
            f.write(body)
    else:
        path.write_text(body, encoding="utf-8")
    return path


def write_tote_db(directory: Path) -> Path:
    path = directory / "tote.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE gestalts (gestalt_id TEXT PRIMARY KEY, glyph TEXT, lexical_form TEXT NOT NULL,
            sense TEXT NOT NULL, route TEXT NOT NULL, recoverability_note TEXT NOT NULL);
        CREATE TABLE tote_loops (loop_id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, domain TEXT NOT NULL,
            objective TEXT NOT NULL, initial_test TEXT NOT NULL, exit_predicate TEXT NOT NULL,
            max_iterations INTEGER NOT NULL, epistemic_status TEXT NOT NULL);
        CREATE TABLE loop_gestalts (loop_id TEXT NOT NULL, gestalt_id TEXT NOT NULL, role TEXT NOT NULL,
            PRIMARY KEY (loop_id, gestalt_id, role));
        CREATE TABLE tote_steps (loop_id TEXT NOT NULL, step_index INTEGER NOT NULL, phase TEXT NOT NULL,
            operator_id TEXT, plain_text TEXT NOT NULL, nych_text TEXT NOT NULL,
            PRIMARY KEY (loop_id, step_index));
        INSERT INTO gestalts VALUES ('test', NULL, 'test', 'software evaluation', 'G', 'n');
        INSERT INTO tote_loops VALUES ('code.unit_test_repair', 'Unit-test repair', 'software-engineering',
            'Make the selected test suite pass.', 'Run the unchanged tests.', 'The test suite exits successfully.',
            8, 'CANONICAL');
        INSERT INTO loop_gestalts VALUES ('code.unit_test_repair', 'test', 'object');
        INSERT INTO tote_steps VALUES ('code.unit_test_repair', 0, 'TEST', 'external_observe',
            'Run the unchanged tests.', 'run');
        INSERT INTO tote_steps VALUES ('code.unit_test_repair', 1, 'OPERATE', 'execute',
            'Execute the selected operation.', 'do');
        INSERT INTO tote_steps VALUES ('code.unit_test_repair', 2, 'EXIT', NULL,
            'The test suite exits successfully.', 'exit');
    """)
    conn.commit()
    conn.close()
    return path


class D4RuleTests(unittest.TestCase):
    def test_approved_confidence_rules(self):
        self.assertEqual(confidence("roofing", "roofing"), 1.0)
        self.assertEqual(confidence("roofer", "roofing"), 0.80)
        self.assertEqual(confidence("constructing", "construction"), 0.80)
        self.assertEqual(confidence("roofs", "roofing"), 0.0)   # plural "s" is not a listed suffix
        self.assertFalse(suffix_match("go", "goer"))             # fewer than 3 shared letters


class D4TaggerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.tagger = load_tagger(write_vocabulary(self.dir))

    def tearDown(self):
        self.tmp.cleanup()

    def test_plain_and_gzipped_files_load_the_same(self):
        plain = D4Vocabulary.load(write_vocabulary(self.dir, gz=False))
        self.assertEqual(plain.entries, self.tagger.vocabulary.entries)

    def test_hierarchy_comes_from_the_codes(self):
        self.assertIsNone(self.tagger.parent["23"])
        self.assertEqual(self.tagger.parent["238"], "23")
        self.assertEqual(self.tagger.parent["23816"], "238")
        self.assertEqual(self.tagger.parent["327"], "31-33")

    def test_descends_one_level_at_a_time(self):
        result = self.tagger.tag("We are roofing the house and pouring concrete")
        self.assertEqual(result["domains"], ["naics:23"])
        self.assertTrue(result["resolved"])
        levels = [[row["domain"] for row in level] for level in result["path"]]
        self.assertEqual(levels, [["naics:23"], ["naics:238"], ["naics:23811", "naics:23816"]])
        self.assertEqual(result["tiers"]["naics:23"], {"intermediate": 1, "novice": 1})
        self.assertEqual(result["llm_calls"], 0)

    def test_ties_are_all_kept(self):
        result = self.tagger.tag("concrete")
        self.assertEqual(result["domains"], ["naics:23", "naics:31-33"])

    def test_longest_phrase_wins(self):
        terms = [m["term"] for m in self.tagger.tag("a poured concrete foundation")["matches"]]
        self.assertEqual(terms, ["poured concrete foundation"])

    def test_no_match_is_unresolved_not_a_guess(self):
        result = self.tagger.tag("hello there")
        self.assertEqual(result["domains"], [UNRESOLVED])
        self.assertFalse(result["resolved"])
        self.assertEqual(result["path"], [])

    def test_occupation_only_evidence_does_not_resolve_a_naics_domain(self):
        result = self.tagger.tag("fix the unit tests")
        self.assertEqual(result["domains"], [UNRESOLVED])
        self.assertEqual([o["domain"] for o in result["occupations"]], ["onet:15-1253.00"])

    def test_deterministic(self):
        text = "roofing and concrete and software"
        self.assertEqual(self.tagger.tag(text), self.tagger.tag(text))

    def test_wrong_table_is_refused(self):
        bad = self.dir / "bad.tsv"
        bad.write_text("a\tb\n1\t2\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            D4Vocabulary.load(bad)


def say(text: str) -> NaturalLanguageInput:
    return NaturalLanguageInput(text=text, speaker="test_user", perspective="first", tense="present")


# The wiring sentences contain "build" / "test" because the runtime's Machine B
# check rejects any text with no built-in symbol; that limit predates this change.
class Stage7WiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.vocab = str(write_vocabulary(self.dir))
        self.db = str(write_tote_db(self.dir))

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_run_says_it_used_the_placeholder_list(self):
        result = run_pipeline(say("Fix the failing unit tests in the software"))
        record = result.packet.metadata_refs["domain_expansion"]
        self.assertEqual(record["domain_source"], "placeholder-8-domains")

    def test_d4_domain_reaches_the_context(self):
        config = PipelineConfig(d4_vocabulary_path=self.vocab)
        result = run_pipeline(say("I want to build a test for roofing with concrete"), config)
        self.assertEqual(result.context.domain, "naics:23")
        self.assertEqual(result.context.subdomains, ["naics:238", "naics:23811", "naics:23816"])
        record = result.packet.metadata_refs["domain_expansion"]
        self.assertEqual(record["domain_source"], "nych-d4-runtime/1")
        self.assertEqual(record["tote_source"], "not-configured")
        self.assertTrue(result.validation.valid)

    def test_real_tote_loop_is_the_candidate_that_runs(self):
        config = PipelineConfig(d4_vocabulary_path=self.vocab, tote_db_path=self.db)
        result = run_pipeline(say("Fix the failing unit tests in the software"), config)
        record = result.packet.metadata_refs["domain_expansion"]
        self.assertEqual(result.context.domain, "naics:54")
        self.assertEqual(record["tote_source"], "tote_lookup")
        self.assertEqual(record["tote_loop"], "code.unit_test_repair")
        self.assertTrue(result.validation.valid)

    def test_no_loop_match_is_disclosed(self):
        config = PipelineConfig(d4_vocabulary_path=self.vocab, tote_db_path=self.db)
        result = run_pipeline(say("I want to build a roofing frame over concrete"), config)
        record = result.packet.metadata_refs["domain_expansion"]
        self.assertEqual(record["tote_source"], "placeholder")
        self.assertIsNone(record["tote_loop"])
        self.assertTrue(record["tote_fallback_reason"])

    def test_unresolved_text_still_runs_and_says_so(self):
        config = PipelineConfig(d4_vocabulary_path=self.vocab, tote_db_path=self.db)
        result = run_pipeline(say("I want to build a test"), config)
        self.assertEqual(result.context.domain, UNRESOLVED)
        self.assertFalse(result.packet.metadata_refs["domain_expansion"]["resolved"])

    def test_missing_vocabulary_is_an_error_not_a_silent_fallback(self):
        config = PipelineConfig(d4_vocabulary_path=str(self.dir / "absent.tsv.gz"))
        with self.assertRaises(DomainExpansionError):
            run_pipeline(say("We are roofing the house"), config)

    def test_wired_run_is_deterministic(self):
        config = PipelineConfig(d4_vocabulary_path=self.vocab, tote_db_path=self.db)
        a = run_pipeline(say("Fix the failing unit tests in the software"), config)
        b = run_pipeline(say("Fix the failing unit tests in the software"), config)
        self.assertEqual(a.packet.metadata_refs["domain_expansion"],
                         b.packet.metadata_refs["domain_expansion"])
        self.assertEqual(a.context.to_dict(), b.context.to_dict())


if __name__ == "__main__":
    unittest.main()
