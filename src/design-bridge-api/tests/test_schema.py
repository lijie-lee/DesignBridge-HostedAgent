import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator


ROOT = Path(__file__).parents[3]
SCHEMA = json.loads((ROOT / "contracts/design-command.schema.json").read_text())
PACKAGED_SCHEMA = ROOT / "src/design-bridge-api/design-command.schema.json"


class DesignCommandSchemaTests(unittest.TestCase):
    def test_function_package_contains_canonical_schema(self):
        self.assertEqual(
            json.loads(PACKAGED_SCHEMA.read_text()),
            SCHEMA,
        )

    def test_representative_command_is_valid(self):
        command = {
            "version": 1,
            "name": "Dashboard",
            "variables": [
                {"ref": "brand", "type": "COLOR", "value": "#2563EB"}
            ],
            "nodes": [
                {
                    "type": "COMPONENT_SET",
                    "ref": "button-set",
                    "name": "Button",
                    "variants": [
                        {
                            "type": "COMPONENT",
                            "ref": "button-primary",
                            "name": "Kind=Primary",
                            "children": [
                                {"type": "TEXT", "content": "Continue"}
                            ],
                        }
                    ],
                },
                {
                    "type": "FRAME",
                    "name": "Screen",
                    "children": [
                        {
                            "type": "IMAGE",
                            "url": "https://example.com/hero.png",
                            "width": 320,
                            "height": 180,
                        },
                        {"type": "INSTANCE", "componentRef": "button-primary"},
                    ],
                },
            ],
        }

        Draft202012Validator(SCHEMA).validate(command)

    def assert_invalid(self, command):
        self.assertTrue(list(Draft202012Validator(SCHEMA).iter_errors(command)))

    def test_unknown_node_type_is_rejected(self):
        self.assert_invalid(
            {
                "version": 1,
                "name": "Bad",
                "variables": [],
                "nodes": [{"type": "VIDEO"}],
            }
        )

    def test_unknown_property_is_rejected(self):
        self.assert_invalid(
            {
                "version": 1,
                "name": "Bad",
                "variables": [],
                "nodes": [{"type": "TEXT", "content": "Hi", "blur": 4}],
            }
        )

    def test_malformed_color_is_rejected(self):
        self.assert_invalid(
            {
                "version": 1,
                "name": "Bad",
                "variables": [
                    {"ref": "brand", "type": "COLOR", "value": "blue"}
                ],
                "nodes": [],
            }
        )

    def test_instance_without_component_reference_is_rejected(self):
        self.assert_invalid(
            {
                "version": 1,
                "name": "Bad",
                "variables": [],
                "nodes": [{"type": "INSTANCE"}],
            }
        )


if __name__ == "__main__":
    unittest.main()