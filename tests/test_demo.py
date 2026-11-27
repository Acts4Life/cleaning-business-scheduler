import io
import unittest
from contextlib import redirect_stdout

from app import demo


class DemoTests(unittest.TestCase):
    def test_demo_runs_on_sample_data_and_explains_what_it_skipped(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            demo.main()
        out = buf.getvalue()
        self.assertIn("Client A", out)
        self.assertIn("Could not place", out)
        self.assertIn("needs a first visit", out)      # unknown duration is never invented


if __name__ == "__main__":
    unittest.main()
