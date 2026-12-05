"""Unit tests for the C preprocessor."""

import tempfile
import unittest
from pathlib import Path

from tsp50cc.preprocessor import Preprocessor, PreprocessorError


class TestPreprocessor(unittest.TestCase):
    def test_object_and_function_macros(self):
        src = """
        #define SCALE 4
        #define ADD_MUL(a, b) (((a) + (b)) * SCALE)
        uint8_t x = ADD_MUL(2, 3);
        """
        out = Preprocessor().preprocess(src)
        self.assertIn("(((2) + (3)) * 4)", out)

    def test_conditionals_and_undef(self):
        src = """
        #define FOO 2
        #if FOO == 1
        int a = 1;
        #elif FOO == 2
        int a = 2;
        #else
        int a = 3;
        #endif
        #undef FOO
        #ifndef FOO
        int b = 10;
        #endif
        """
        out = Preprocessor().preprocess(src)
        self.assertIn("int a = 2;", out)
        self.assertNotIn("int a = 1;", out)
        self.assertIn("int b = 10;", out)

    def test_builtin_header_include(self):
        src = """
        #include <tsp50c.h>
        void f(void) { PA_DOR = 0x55; }
        """
        pp = Preprocessor(defines={"__IO_BASE__": "0x80", "__TSP50C11__": "1"})
        out = pp.preprocess(src)
        self.assertIn("typedef unsigned char uint8_t;", out)
        self.assertIn("0x80 + 3", out)

    def test_quoted_local_include(self):
        with tempfile.TemporaryDirectory() as tmp:
            hdr = Path(tmp) / "defs.h"
            hdr.write_text("#define MAGIC 42\n", encoding="utf-8")
            pp = Preprocessor(include_dirs=[tmp])
            out = pp.preprocess('#include "defs.h"\nint x = MAGIC;\n', filename=str(Path(tmp) / "main.c"))
            self.assertIn("int x = 42;", out)

    def test_comment_stripping_and_line_continuation(self):
        src = """
        // single line comment
        #define TWICE(x) \\
            ((x) + (x))
        /* multi
           line */
        int y = TWICE(5); // trailing
        """
        out = Preprocessor().preprocess(src)
        self.assertNotIn("single line", out)
        self.assertNotIn("multi", out)
        self.assertIn("((5) + (5))", out)

    def test_unterminated_if_raises(self):
        with self.assertRaises(PreprocessorError):
            Preprocessor().preprocess("#ifdef FOO\nint x = 1;\n")


if __name__ == "__main__":
    unittest.main()
