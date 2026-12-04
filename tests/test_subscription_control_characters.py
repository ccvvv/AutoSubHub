import unittest

from build import parse_source, strip_disallowed_control_chars


class SubscriptionControlCharacterTests(unittest.TestCase):
    def test_strips_c1_control_characters_but_preserves_yaml_whitespace(self):
        source = "name:\t测试节点\u0080\nnext: value\r\n"
        cleaned, removed = strip_disallowed_control_chars(source)
        self.assertEqual(removed, 1)
        self.assertEqual(cleaned, "name:\t测试节点\nnext: value\r\n")

    def test_clash_yaml_with_c1_control_character_still_parses(self):
        source = """proxies:
  - name: 测试节点\u0080
    type: trojan
    server: example.com
    port: 443
    password: test-password
"""
        nodes, rejected = parse_source(source)
        self.assertEqual(rejected, 0)
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0]["name"], "测试节点")


if __name__ == "__main__":
    unittest.main()
