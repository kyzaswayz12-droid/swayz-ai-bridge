import unittest
from decimal import Decimal

from trading.risk import PortfolioRisk

D = Decimal

class TestPortfolioRisk(unittest.TestCase):
    def test_gross_exposure_at_limit_is_allowed(self):
        """Verify that gross exposure exactly equal to the allowed limit is accepted.

        We simulate a portfolio where current gross exposure plus a proposed notional
        equals equity * max_gross_exposure_fraction. Using Decimal for precise
        arithmetic and to avoid floating point rounding issues.
        """
        risk = PortfolioRisk()
        starting_equity = D("100000")
        equity = D("99500")  # small loss but below daily loss threshold
        peak_equity = D("110000")  # peak larger than current equity

        # current gross exposure and proposed notional such that their sum equals the allowed limit
        max_gross = equity * risk.max_gross_exposure_fraction
        # choose current gross exposure as half the limit and proposed notional as the remaining half
        current_gross = (max_gross / D("2"))
        proposed_notional = max_gross - current_gross

        # Sanity checks using Decimal arithmetic
        self.assertEqual(current_gross + proposed_notional, max_gross)
        self.assertEqual(current_gross + proposed_notional, equity * risk.max_gross_exposure_fraction)

        # This should not raise
        try:
            risk.validate(
                starting_equity=starting_equity,
                equity=equity,
                peak_equity=peak_equity,
                gross_exposure=current_gross,
                proposed_notional=proposed_notional,
                kill_switch=False,
            )
        except Exception as e:
            self.fail(f"validate() raised an exception unexpectedly: {e}")

if __name__ == "__main__":
    unittest.main()
