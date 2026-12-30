# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

import sqlite3
import unittest
from collections import Counter
from contextlib import closing

from sql_rewrite_scorecard.ast_visitors import analyze_query_tokens
from sql_rewrite_scorecard.gate import scan_sql_text
from sql_rewrite_scorecard.tokens import runs_before_grouping, tokenize_sql

COMPARISONS = (
    ("IS NOT", "<>"),
    ("IS", "="),
    ("IS DISTINCT FROM", "<>"),
    ("IS NOT DISTINCT FROM", "="),
)


class TestRule15PredicateClauses(unittest.TestCase):
    def test_distinct_alias_keeps_real_from_clause(self) -> None:
        tokens = tokenize_sql("SELECT a AS distinct FROM t")
        self.assertEqual(analyze_query_tokens(tokens).outer.sources, {("t", "t")})
        self.assertTrue(runs_before_grouping(tokens, len(tokens) - 1))

    def test_comparison_from_does_not_start_grouping_input(self) -> None:
        for op in ("IS DISTINCT FROM", "IS NOT DISTINCT FROM"):
            with self.subTest(operator=op):
                tokens = tokenize_sql(f"SELECT CASE WHEN a {op} b THEN 1 ELSE 0 END FROM t")
                self.assertFalse(runs_before_grouping(tokens, tokens.index(("WORD", "THEN"))))
                self.assertTrue(runs_before_grouping(tokens, len(tokens) - 1))
                self.assertEqual(analyze_query_tokens(tokens).outer.sources, {("t", "t")})

    def test_rule15_having_and_case_when(self) -> None:
        for nullable in (True, False):
            constraint = "" if nullable else " NOT NULL"

            with closing(sqlite3.connect(":memory:")) as conn:
                conn.execute(
                    f"CREATE TABLE t (a INT{constraint}, b INT{constraint})"
                )

                for operator, rewrite in COMPARISONS:
                    queries = {
                        "HAVING": (
                            f"SELECT a, b FROM t GROUP BY a, b "
                            f"HAVING a {operator} b"
                        ),
                        "CASE WHEN": (
                            f"SELECT CASE WHEN a {operator} b "
                            f"THEN 1 ELSE 0 END FROM t"
                        ),
                    }

                    for clause, query in queries.items():
                        with self.subTest(
                            nullable=nullable,
                            operator=operator,
                            clause=clause,
                        ):
                            findings = scan_sql_text(
                                conn, query, rules="rule15"
                            )

                            self.assertEqual(len(findings), 1)
                            self.assertEqual(findings[0].display_operator, operator)
                            self.assertIn(f"t.a {rewrite} t.b", findings[0].reason)
                            self.assertEqual(findings[0].rule, "rule15")
                            self.assertEqual(
                                findings[0].allowed, not nullable
                            )

    def test_distinct_from_where_and_outer_join(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE m (id INTEGER NOT NULL, x INTEGER NOT NULL)")
            for operator, rewrite in COMPARISONS:
                with self.subTest(operator=operator):
                    query = f"SELECT id FROM m WHERE m.id {operator} m.x"
                    (finding,) = scan_sql_text(conn, query, rules="rule15")
                    self.assertTrue(finding.allowed)
                    self.assertIn(f"m.id {rewrite} m.x", finding.reason)

                    query = (
                        "SELECT m.id FROM m LEFT JOIN m AS r ON m.id = r.id "
                        f"WHERE m.id {operator} r.x"
                    )
                    (finding,) = scan_sql_text(conn, query, rules="rule15")
                    self.assertFalse(finding.allowed)
                    self.assertIn("null-extended", finding.reason)

    def test_sqlite_oracle_predicate_equivalence(self) -> None:
        for nullable in (True, False):
            constraint = "" if nullable else " NOT NULL"
            rows = (
                [(1, 1), (1, None), (None, None)]
                if nullable
                else [(1, 1), (1, 2)]
            )

            with closing(sqlite3.connect(":memory:")) as conn:
                conn.execute(
                    f"CREATE TABLE t (a INT{constraint}, b INT{constraint})"
                )
                conn.executemany("INSERT INTO t VALUES (?, ?)", rows)

                for original, rewritten in COMPARISONS:
                    if "DISTINCT" in original and sqlite3.sqlite_version_info < (3, 39):
                        continue
                    for template in (
                        "SELECT a, b FROM t GROUP BY a, b HAVING a {} b",
                        "SELECT CASE WHEN a {} b THEN 1 ELSE 0 END FROM t",
                    ):
                        with self.subTest(
                            nullable=nullable,
                            operator=original,
                            query=template,
                        ):
                            original_rows = Counter(
                                conn.execute(template.format(original))
                            )
                            rewritten_rows = Counter(
                                conn.execute(template.format(rewritten))
                            )

                            if nullable:
                                self.assertNotEqual(
                                    original_rows, rewritten_rows
                                )
                            else:
                                self.assertEqual(
                                    original_rows, rewritten_rows
                                )


    def test_rule15_skips_boolean_truth_tests(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE r (id INT NOT NULL, x INT, flag INT)")
            for keyword in ("TRUE", "FALSE", "UNKNOWN"):
                for operator in ("IS", "IS NOT"):
                    for query in (
                        f"SELECT id FROM r WHERE flag {operator} {keyword}",
                        f"SELECT id FROM r WHERE (x > 0) {operator} {keyword}",
                    ):
                        with self.subTest(query=query):
                            findings = scan_sql_text(
                                conn, query, rules="rule15"
                            )
                            self.assertEqual(findings, [])

    def test_rule15_keeps_quoted_truth_keyword_columns(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute('CREATE TABLE r (id INT NOT NULL, flag INT, "true" INT)')
            findings = scan_sql_text(
                conn,
                'SELECT id FROM r WHERE flag IS "true"',
                rules="rule15",
            )
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].rule, "rule15")
            self.assertFalse(findings[0].allowed)


if __name__ == "__main__":
    unittest.main()
