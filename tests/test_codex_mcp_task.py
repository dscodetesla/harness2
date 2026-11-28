import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness2 import codex_mcp_task as m

class CodexMCPTaskTests(unittest.TestCase):
    def config(self, directory, url="https://example.invalid/mcp"):
        p = Path(directory) / "config.toml"
        p.write_text('[mcp_servers.n8n]\nurl = ' + json.dumps(url) + '\n')
        return p

    def test_rejects_unallowed_tool_and_secrets_in_url(self):
        with self.assertRaises(ValueError):
            m.run("n8n", "n8n_delete_workflow", "test")
        with tempfile.TemporaryDirectory() as d:
            path = self.config(d, "https://example.invalid/mcp?token=secret")
            with self.assertRaises(ValueError):
                m.run("n8n", "n8n_health_check", "test", config_path=path)

    @patch("harness2.codex_mcp_task.subprocess.run")
    def test_credential_error_cannot_become_success(self, call):
        call.return_value.returncode = 0
        call.return_value.stdout = '{"type":"turn.completed"}\n'
        call.return_value.stderr = "AuthRequired"
        with tempfile.TemporaryDirectory() as d:
            response = m.run("n8n", "n8n_health_check", "test", config_path=self.config(d))
        self.assertEqual(response["state"], "tool_not_verified")
        self.assertFalse(response["invocation_verified"])
        args = call.call_args.args[0]
        self.assertIn("--ignore-user-config", args)
        self.assertIn("read-only", args)
        self.assertTrue(any("enabled_tools" in v for v in args))
        self.assertNotIn("example.invalid", str(response))

    @patch("harness2.codex_mcp_task.subprocess.run")
    def test_success_requires_observed_exact_tool_call(self, call):
        call.return_value.returncode = 0
        call.return_value.stderr = ""
        call.return_value.stdout = '\n'.join([
            json.dumps({"type":"item.completed", "item": {"type":"mcp_tool_call", "server":"n8n",
              "tool":"n8n_health_check", "status":"completed", "error":None}}),
            json.dumps({"type":"turn.completed"})])
        with tempfile.TemporaryDirectory() as d:
            path = self.config(d)
            response = m.run("n8n","n8n_health_check","test",config_path=path)
            self.assertEqual(response["state"],"completed")
            call.return_value.stdout = '{"type":"turn.completed"}'
            self.assertEqual(m.run("n8n","n8n_health_check","test",config_path=path)["state"],"tool_not_verified")

if __name__ == "__main__":
    unittest.main()
