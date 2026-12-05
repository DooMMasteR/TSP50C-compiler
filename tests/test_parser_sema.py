"""Unit tests for C parser, semantic analyzer, and static RAM overlay allocator."""

import unittest

from tsp50cc.cli import CompileError, compile_c


class TestParserAndSema(unittest.TestCase):
    def test_recursion_rejected(self):
        src = """
        #include <tsp50c.h>
        uint8_t fact(uint8_t n) {
            if (n <= 1) return 1;
            return fact(n - 1);
        }
        uint8_t main(void) { return fact(4); }
        """
        with self.assertRaises(CompileError) as ctx:
            compile_c(src)
        self.assertIn("Recursion", str(ctx.exception))

    def test_stack_depth_limit_exceeded(self):
        src = """
        #include <tsp50c.h>
        uint8_t f4(uint8_t x) { return x + 1; }
        uint8_t f3(uint8_t x) { return f4(x); }
        uint8_t f2(uint8_t x) { return f3(x); }
        uint8_t f1(uint8_t x) { return f2(x); }
        uint8_t main(void) { return f1(5); }
        """
        with self.assertRaises(CompileError) as ctx:
            compile_c(src)
        self.assertIn("3-level hardware stack", str(ctx.exception))

    def test_stack_depth_warning_with_isr(self):
        src = """
        #include <tsp50c.h>
        uint8_t f3(uint8_t x) { return x + 1; }
        uint8_t f2(uint8_t x) { return f3(x); }
        uint8_t f1(uint8_t x) { return f2(x); }
        __interrupt(INT1_PB1) void isr(void) { PA_DOR = 1; }
        uint8_t main(void) { return f1(1); }
        """
        res = compile_c(src)
        self.assertTrue(any("exceeds 3-level hardware stack" in w for w in (res.warnings or [])))

    def test_invalid_interrupt_vector_rejected(self):
        src = """
        __interrupt(0x13) void isr(void) {}
        void main(void) {}
        """
        with self.assertRaises(CompileError) as ctx:
            compile_c(src)
        self.assertIn("Invalid interrupt vector", str(ctx.exception))

    def test_ram_overflow_on_c04(self):
        src = """
        #include <tsp50c.h>
        uint8_t buf[46];
        void main(void) { buf[0] = 1; }
        """
        # 4 scratch + 46 buf = 50 > 48 bytes GP RAM on tsp50c04
        with self.assertRaises(CompileError) as ctx:
            compile_c(src, target_name="tsp50c04")
        self.assertIn("RAM overflow", str(ctx.exception))

    def test_ram_overlay_reuses_sibling_frames(self):
        src = """
        #include <tsp50c.h>
        uint8_t leaf_a(uint8_t p) {
            uint8_t arr[20];
            arr[0] = p;
            return arr[0];
        }
        uint8_t leaf_b(uint8_t p) {
            uint8_t arr[20];
            arr[0] = p;
            return arr[0];
        }
        uint8_t main(void) {
            return leaf_a(1) + leaf_b(2);
        }
        """
        # Both leaf_a and leaf_b are siblings called by main -> share RAM overlay on 48B tsp50c04!
        res = compile_c(src, target_name="tsp50c04")
        self.assertLessEqual(res.ram.total_bytes_used, 48)

    def test_missing_main_rejected(self):
        with self.assertRaises(CompileError):
            compile_c("void foo(void) {}")

    def test_const_lvalue_assignment_rejected(self):
        src = """
        const unsigned char tbl[3] = {1, 2, 3};
        void main(void) { tbl[0] = 9; }
        """
        with self.assertRaises(CompileError):
            compile_c(src)


if __name__ == "__main__":
    unittest.main()
