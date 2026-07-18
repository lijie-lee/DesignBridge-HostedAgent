import pathlib
import unittest


SKILL_PATH = (
    pathlib.Path(__file__).parents[1]
    / "skills"
    / "ui-regression-review"
    / "SKILL.md"
)


class UiRegressionReviewSkillTests(unittest.TestCase):
    def test_declares_hosted_review_contract(self):
        skill = SKILL_PATH.read_text()

        self.assertTrue(skill.startswith("---\nname: ui-regression-review\n"))
        self.assertIn("full GitHub pull request URL", skill)
        self.assertIn("github-mcp-readonly", skill)
        self.assertNotIn("inspect_figma_design", skill)
        self.assertIn("Figma validation: skipped (not available)", skill)
        self.assertIn("<!-- ui-regression-gate -->", skill)
        self.assertIn("PASSED|NEEDS_MANUAL_REVIEW|BLOCKED", skill)
        self.assertIn("Do not edit", skill)
        self.assertIn("Do not post", skill)


if __name__ == "__main__":
    unittest.main()