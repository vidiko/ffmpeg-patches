# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
"""Replay the else comment of FFmpeg's libx264.c that named the wrong hint type."""

from __future__ import annotations

import time
import unittest

from scripts import upstream_lint, upstream_lint_else

PATH = "libavcodec/libx264.c"
CHANGED = "info->type == AV_VIDEO_HINT_TYPE_CHANGED"
CONSTANT = "info->type == AV_VIDEO_HINT_TYPE_CONSTANT"
NUMBERS = "0 1.5 .5 1. 1e5 1e+5 1E-5 0x1p+3 0X1P-3 1.5f 10ull 1'000 0xff'ff 1..2 9a$b"
OPERATORS = (
    "[ ] ( ) { } . -> ++ -- & * + - ~ ! / % << >> < > <= >= == != ^ | && || ? : :: ; ... "
    "= *= /= %= += -= <<= >>= &= ^= |= , # ## <: :> <% %> %: %:%:"
)


def chain(comment: str, first: str = f"if ({CHANGED})") -> str:
    """Return the two branches of setup_mb_info() with a chosen else comment."""
    return f"    {first} {{\n        a = f(1);\n    }} else {comment} {{\n        a = 0;\n    }}\n"


class ElseCommentTest(unittest.TestCase):
    """An else comment may not name a condition its chain already took."""

    def count(self, source: str, added: set[int] | None = None) -> int:
        """Return how often the else comment rule fails, by default with every line added."""
        lines = set(range(1, source.count("\n") + 2)) if added is None else added
        reports = upstream_lint._file_rules(PATH, source, lines)[1]
        return sum("finding: " in line and "else comment" in line for line in reports)

    def test_no_added_line_is_no_failure(self) -> None:
        """An empty set of added lines means that nothing was added."""
        self.assertEqual(self.count(chain(f"/* if ({CHANGED}) */"), set()), 0)

    def test_repeated_condition_fails(self) -> None:
        """The comment as it stood in libx264.c fails with its line and condition."""
        source = chain(f"/* if ({CHANGED}) */")
        count, reports = upstream_lint._file_rules(PATH, source, {3})
        self.assertEqual(count, 1)
        self.assertEqual(
            reports,
            [
                f"finding: {PATH}:3: else comment repeats the condition of its if: ({CHANGED})",
            ],
        )

    def test_corrected_comment_passes(self) -> None:
        """The comment that names the remaining type passes."""
        self.assertEqual(self.count(chain(f"/* if ({CONSTANT}) */")), 0)

    def test_untouched_comment_is_listed_only(self) -> None:
        """An inherited comment is reported without failing."""
        count, reports = upstream_lint._file_rules(PATH, chain(f"/* if ({CHANGED}) */"), {2})
        self.assertEqual(count, 0)
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0].startswith(f"pre-existing (untouched): {PATH}:3: "))

    def test_any_added_line_of_the_comment_fails(self) -> None:
        """A comment over two lines fails when either is added, not for the lines around it."""
        source = chain("/* if (info->type ==\n        AV_VIDEO_HINT_TYPE_CHANGED) */")
        for line, expected in ((2, 0), (3, 1), (4, 1), (5, 0)):
            with self.subTest(line=line):
                self.assertEqual(self.count(source, {line}), expected)

    def test_lines_between_the_else_and_the_comment_do_not_count(self) -> None:
        """Only an added line of the else or of the repeated condition itself fails."""
        between = "\n    /* new\n     * explanation */\n    // more\n"
        for source, touched in (
            (chain(f"{between}    /* if (x) */", "if (x)"), {3, 7}),
            (chain(f"{between}    /* if\n(x) */", "if (x)"), {3, 7, 8}),
            (chain(f"{between}    /* if (x) */", "if (x)").replace("else", "el\\\nse"), {3, 4, 8}),
            (chain("/* if (x) */\n    /* new */", "if (x)"), {3}),
        ):
            last = source.count("\n") + 1
            found = {line for line in range(1, last + 1) if self.count(source, {line})}
            with self.subTest(source=source):
                self.assertEqual(found, touched)

    def test_literals_are_compared_verbatim(self) -> None:
        """Slashes, spaces and escaped quotes inside a literal are part of the condition."""
        for taken, named, expected in (
            ('s(u, "http://a", 0)', 's(u, "http://b", 0)', 0),
            ('s(u, "http://a", 0)', 's(u,"http://a",0)', 1),
            ('s(a, "a b")', 's(a, "ab")', 0),
            ("c == ' '", "c == ''", 0),
            (r's(a, "\"//x")', r's(a, "\"//y")', 0),
        ):
            with self.subTest(taken=taken, named=named):
                source = chain(f"/* if ({named}) */", f"if ({taken})")
                self.assertEqual(self.count(source), expected)

    def test_else_inside_a_string_does_not_hide_the_next(self) -> None:
        """A string that opens a comment after else leaves the real comment visible."""
        source = '    p("else /*");\n' + chain("/* if (x) */", "if (x)")
        self.assertEqual(self.count(source), 1)

    def test_spelling_variants_fail(self) -> None:
        """Spacing, a tight comment, a line comment and a split comment do not hide it."""
        for source in (
            chain("/*if (info->type==AV_VIDEO_HINT_TYPE_CHANGED)*/"),
            chain(f"/* if ({CHANGED}) {{ */"),
            chain("/* if (info->type ==\n              AV_VIDEO_HINT_TYPE_CHANGED) */"),
            f"    if ({CHANGED}) {{\n    }} else // if ({CHANGED})\n        a = 0;\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.count(source), 1)

    def test_every_comment_after_the_else_counts(self) -> None:
        """The label may stand on its own line, after other comments or before them."""
        for comment, expected in (
            ("\n    /* if (x) */", 1),
            ("\n\n    // if (x)\n   ", 1),
            ("/* c */ /* if (x) */", 1),
            ("// c\n    /* if (x) */", 1),
            ("/* if (x) */ /* c */", 1),
            ("/* if (x) */ // if (x)\n", 2),
            ("/* c */ /* if (y) */", 0),
            ("// /* c\n    /* if (x) */", 1),
            ("{ /* if (x) */ }", 0),
            ("/** if (x) */", 1),
            ("/*\n     * if (x) {\n     */", 1),
            ("/// if (x)\n", 1),
            ("/*! if (x) */", 1),
            ("//! if (x)\n", 1),
            ("/* !if (x) */", 0),
            ("// ! if (x)\n", 0),
            ("/*! !if (x) */", 0),
            ("/*\n     * !if (x)\n     */", 0),
            ("/* if (*x) */", 0),
            ("/* if (x) && *y */", 0),
        ):
            with self.subTest(comment=comment):
                self.assertEqual(self.count(chain(comment, "if (x)")), expected)

    def test_frame_stars_are_no_part_of_a_wrapped_condition(self) -> None:
        """A star before a blank frames the line; one right before a name is an operator."""
        framed = "/*\n     * if (x &&\n     *     y)\n     */"
        for comment, taken, expected in (
            (framed, "x && y", 1),
            (framed, "x && *y", 0),
            ("/* if (x &&\n     **\n     * y) */", "x && y", 1),
            ("/* if (x &&\n     *y) */", "x && *y", 1),
            ("/* if (x &&\n     *y) */", "x && y", 0),
        ):
            with self.subTest(comment=comment, taken=taken):
                self.assertEqual(self.count(chain(comment, f"if ({taken})")), expected)

    def test_every_branch_of_the_chain_counts(self) -> None:
        """The first and the middle condition are both taken before the last else."""
        head = "    if (f(x) == 1) {\n        g();\n    } "
        for named, expected in (("f(x) == 1", 1), ("x == 2", 1), ("x == 3", 0)):
            with self.subTest(named=named):
                tail = chain(f"/* if ({named}) */", "else if (x == 2)").lstrip()
                self.assertEqual(self.count(head + tail), expected)

    def test_text_between_else_and_if_does_not_end_the_chain(self) -> None:
        """A long comment or line comments keep the first branch in the chain."""
        for gap in (f"/* {'long ' * 20}*/\n    ", "// two\n    // lines\n    "):
            source = (
                f"    if (a) {{\n    }} else {gap}if (b) {{\n    }} else /* if (a) */ {{\n    }}\n"
            )
            with self.subTest(gap=gap):
                self.assertEqual(self.count(source), 1)

    def test_operators_are_compared_as_tokens(self) -> None:
        """White space separates operators; line splices go before the tokens are read."""
        for taken, named, expected in (
            ("x + ++y", "x++ + y", 0),
            ("x - -y", "x --y", 0),
            ("a & &b", "a && b", 0),
            ("x+ ++y", "x + ++y", 1),
            ("x+++y", "x++ + y", 1),
            ("sizeof x", "sizeofx", 0),
            ("x == \\\n  1", "x == 1", 1),
            ("x == 1", "x == \\\n  1", 1),
            ('s("a\\\nb")', 's("ab")', 1),
            ("sizeof\\\nx", "sizeof x", 0),
            ("sizeof\\\nx", "sizeofx", 1),
            ("sizeof\\\r\nx", "sizeofx", 1),
            ("a &\\\n& b", "a && b", 1),
            ("a &\\\n& b", "a & &b", 0),
            ("L'a' == x", "L 'a' == x", 0),
            ('f(u8"x")', 'f(u8 "x")', 0),
            ("L\\\n'a' == x", "L'a' == x", 1),
        ):
            with self.subTest(taken=taken, named=named):
                source = chain(f"/* if ({named}) */", f"if ({taken})")
                self.assertEqual(self.count(source), expected)

    def test_each_kind_of_token_is_read_whole(self) -> None:
        """Every literal prefix, number form and operator is one token, never two."""
        prefixes = ("", "u8", "u", "U", "L")
        literals = [f"{p}{body}" for p in prefixes for body in ("'a'", '"a b"', r"'\''", r'"\\"')]
        words = [
            "x",
            "_a1",
            "sizeof",
            "u8x",
            "a$b",
            "\u00e9t",
            "e\u0301",
            r"\u00e9t",
            r"1\u00e9",
            r"a\U0001F600",
        ]
        for text in (*literals, *words, *NUMBERS.split(), *OPERATORS.split()):
            with self.subTest(text=text):
                self.assertEqual(upstream_lint_else._tokens(f" {text} "), (text,))

    def test_digit_separators_open_no_literal(self) -> None:
        """The apostrophe of 1'000 hides neither the condition nor the code after it."""
        self.assertEqual(self.count(chain("/* if (x == 1'000) */", "if (x == 1'000)")), 1)
        self.assertEqual(self.count(chain("/* if (x == 1'001) */", "if (x == 1'000)")), 0)
        for body in (
            "0xff'ff + '}'",
            "1'000'000 + '}'",
            ".5e+1'0 + '}'",
            "u8'}'",
            "f(L'}', x1)",
            "g(0 ...1'0, '}')",
        ):
            with self.subTest(body=body):
                source = chain("/* if (x) */", "if (x)").replace("f(1)", body)
                self.assertEqual(self.count(source), 1)

    def test_neighbouring_tokens_split_at_the_longest_match(self) -> None:
        """Without a space the longest token is taken first, as in C."""
        for text, expected in (
            ("LL'a'", ("LL", "'a'")),
            ("0xe+1", ("0xe+1",)),
            ("0xf+1", ("0xf", "+", "1")),
            ("a.5", ("a", ".5")),
            ("a+++++b", ("a", "++", "++", "+", "b")),
            ("a/**/b//c", ("a", "b")),
            # clang -dump-raw-tokens ends each unterminated token at the end of the text.
            ("a /* b", ("a",)),
            ("don't  x)", ("don", "'t  x)")),
            (r'q "a\"b) c', ("q", r'"a\"b) c')),
            # C23 6.4.8 allows a digit or an ASCII letter after the separator, nothing else.
            (r"1'\u00e9)", ("1", r"'\u00e9)")),
            ("1'\u00e9)", ("1", "'\u00e9)")),
        ):
            with self.subTest(text=text):
                self.assertEqual(upstream_lint_else._tokens(text), expected)

    def test_splices_keep_the_physical_lines(self) -> None:
        """A splice before or inside the else comment does not move the reported lines."""
        source = chain("/* if (\\\nx) */", "if (x\\\n)")
        self.assertEqual([self.count(source, {line}) for line in (3, 4, 5, 6)], [0, 1, 1, 0])
        reports = upstream_lint._file_rules(PATH, source, {4})[1]
        self.assertTrue(any(line.startswith(f"finding: {PATH}:4: else ") for line in reports))
        spliced = chain("/* if (x) */", "if (x)").replace("else", "el\\\nse")
        self.assertEqual([self.count(spliced, {line}) for line in (2, 3, 4, 5)], [0, 1, 1, 0])
        self.assertEqual(self.count("\\\\\n\n" + chain("/* if (x) */", "if (x)")), 1)

    def test_branches_of_different_configurations_are_no_chain(self) -> None:
        """A branch that a preprocessor conditional may take away is not compared."""
        last = "else /* if (x == 2) */ {\n}\n"
        two = "if (x == 2) {\n}"
        for source, expected in (
            (f"if (x) {{\n}}\n#if F\nelse {two}\n#else\n{last}#endif\n", 0),
            (f"if (x) {{\n#if F\n}} else {two[:-1]}#else\n}} {last[:-2]}#endif\n}}\n", 0),
            (f"{two}\n#  if F\nelse if (y) {{\n}}\n# endif\n{last}", 0),
            (f"if (y) {{\n}} else\n#ifdef F\n{two}\n#endif\n{last}", 0),
            (f"#if F\n{two} else\n#endif\nif (y) {{\n}} {last}", 0),
            (f"{two[:-1]}#if F\n}} {last}#endif\n", 0),
            (f"{two[:-1]}#if F\n#elif G\n#else\n#endif\n}} {last}", 1),
            (f"{two[:-1]}#define E 1\n}} {last}", 1),
            (f"if (x) {{\n}}\n#if F\nelse {two}\n#\\\nelse\n{last}#endif\n", 0),
            (f"if (x) {{\n}}\n#if F\nelse {two}\n#el\\\r\nse\n{last}#endif\n", 0),
            (f"if (x) {{\n}}\n#if F\nelse {two}\n/* c */ # /* d */ else\n{last}#endif\n", 0),
            (f"{two[:-1]}/*\n#else\n*/\n}} {last}", 1),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.count(source), expected)

    def test_conditionals_with_the_same_depth_are_told_apart(self) -> None:
        """A body may close and reopen no conditional that began outside it."""
        for inside, expected in (
            ("#if G\n#if H\n#else\n#endif\n#endif\n#if I\n#endif\n", 1),
            ("#endif\n#if G\n", 0),
            ("#else\n", 0),
        ):
            with self.subTest(inside=inside):
                source = f"#if F\nif (x) {{\n{inside}}} else /* if (x) */ {{\n}}\n#endif\n"
                self.assertEqual(self.count(source), expected)
        stray = "#endif\n#else\nif (x) {\n} else /* if (x) */ {\n}\n"
        self.assertEqual(self.count(stray), 1)

    def test_long_files_take_linear_time(self) -> None:
        """Many repeats of one construct do not make the time grow with their square."""
        body = "if (x) {\n#if F\n#endif\n"
        last = "} else /* if (x) */ {\n"
        for name, source, expected in (
            ("chains", f"{body}{last}}}\n" * 12000, 12000),
            ("nesting", body * 12000 + f"{last}}}\n" * 12000, 12000),
            ("closing braces", last * 12000 + "}" * 12000, 0),
            ("labels", chain("\n" + "// if (x)\n" * 60000, "if (x)"), 0),
            ("directive", "#define A /*\n" + " * text\n" * 300000 + " */\n", 0),
            ("conditions", "if (({ " * 2000 + "x" + f" }})) {{\n{last}}}" * 2000, 0),
            ("frame", chain("/*" + "*" * 200000 + "\n" + "*" * 200000 + "x */", "if (x)"), 0),
            ("quotes", chain("/* if (" + '\\"' * 40000 + ") */", "if (x)"), 0),
            ("comments", chain("// if (" + "/* " * 60000 + ")\n", "if (x)"), 0),
        ):
            with self.subTest(name=name):
                added = set() if name == "labels" else None
                start = time.process_time()
                self.assertEqual(self.count(source, added), expected)
                self.assertLess(time.process_time() - start, 5)

    def test_comment_inside_the_condition_does_not_hide_it(self) -> None:
        """The condition is compared without the comments it carries."""
        for taken in ("if (x /* set */)", "if (x // set\n        )"):
            with self.subTest(taken=taken):
                self.assertEqual(self.count(chain("/* if (x) */", taken)), 1)

    def test_other_chains_do_not_count(self) -> None:
        """An inner chain, an earlier chain and a loop have their own conditions."""
        for source in (
            "    if (y) {\n        if (x) {\n        }\n    } else /* if (x) */ {\n    }\n",
            "    if (x) {\n    }\n    if (y) {\n    } else /* if (x) */ {\n    }\n",
            chain("/* if (x) */", "while (x)"),
        ):
            with self.subTest(source=source):
                self.assertEqual(self.count(source), 0)

    def test_text_that_is_no_chain_passes(self) -> None:
        """Prose, strings, comments, directives and broken code give no finding."""
        for source in (
            chain("/* not changed */"),
            chain("/* if the type changed */", "if (the type changed)"),
            f'    s = "if (x) {{ }} else /* if (x) */";\n    /* {CHANGED} */\n',
            "#if X\n#else /* if (X) */\n#endif\n",
            "    if (x)\n        g();\n    else /* if (x) */\n        h();\n",
            "    if (x) {\n    }\n    if (y)\n        g();\n    else /* if (x) */\n        h();\n",
            "    if (x) {\n    } /* else // if (x)\n    */\n",
            "} else /* if (x) */ {\n",
            "if (x) {\n} else if (y) do {\n} else /* if (x) */ {\n}\n",
            "    foreach_if (x) {\n    } else /* if (x) */ {\n    }\n",
            ") {} else /* if (x) */ {\n",
            "else /* if (x) */\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(self.count(source), 0)

    def test_braces_in_literals_do_not_shift_the_match(self) -> None:
        """A brace inside a string or a comment is not a branch boundary."""
        source = '    if (x) {\n        p("}"); /* } */\n    } else /* if (x) */ {\n    }\n'
        self.assertEqual(self.count(source), 1)

    def test_long_chain_stops_at_the_bound(self) -> None:
        """Conditions beyond the chain bound are not read, the ones inside are."""
        links = "".join(f"else if (x == {n}) {{\n}} " for n in range(1, 64))
        for first, expected in (
            ("if (x == 0) {\n} ", 1),
            ("if (x == 0) {\n} else if (y) {\n} ", 0),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    self.count(f"{first}{links}else /* if (x == 0) */ {{\n}}\n"), expected
                )


if __name__ == "__main__":
    unittest.main()
