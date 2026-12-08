"""Tests for optional request logging in the CLI."""

from __future__ import annotations

import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from click.testing import CliRunner
from metaPyScape.rest import ApiException
from mtbsccli import cli as cli_module


class TestRequestLogging(unittest.TestCase):
    def setUp(self):
        self.logfile = cli_module._LOGFILE

    def tearDown(self):
        cli_module._LOGFILE = self.logfile

    def test_log_write_failure_does_not_discard_successful_response(self):
        with tempfile.TemporaryDirectory() as path:
            cli_module._LOGFILE = path
            response = SimpleNamespace(status=200)
            client = SimpleNamespace(
                rest_client=SimpleNamespace(
                    request=lambda *args, **kwargs: response
                )
            )
            cli_module._install_request_logging(client)

            with patch("mtbsccli.cli.click.echo") as echo:
                result = client.rest_client.request("GET", "/samples")

        self.assertIs(result, response)
        echo.assert_called_once()
        self.assertIn("Warning: could not write request log", echo.call_args.args[0])

    def test_log_write_failure_does_not_mask_api_error(self):
        with tempfile.TemporaryDirectory() as path:
            cli_module._LOGFILE = path
            error = ApiException(status=500, reason="Server Error")

            def fail_request(*args, **kwargs):
                raise error

            client = SimpleNamespace(
                rest_client=SimpleNamespace(request=fail_request)
            )
            cli_module._install_request_logging(client)

            with patch("mtbsccli.cli.click.echo"):
                with self.assertRaises(ApiException) as raised:
                    client.rest_client.request("GET", "/samples")

        self.assertIs(raised.exception, error)

    def test_project_info_connection_error_uses_cli_error_handler(self):
        convert_module = types.ModuleType("mtbsccli.convert")
        convert_module._METABOSCAPE_VERSION = "2025b"
        convert_module.build_mztabm = MagicMock()
        project_api = MagicMock()
        project_api.retrieve_project.return_value = object()
        project_api.retrieve_project_info.side_effect = RuntimeError("network timeout")

        with patch.dict(
            "sys.modules",
            {
                "mztab_m_io": types.ModuleType("mztab_m_io"),
                "mtbsccli.convert": convert_module,
            },
        ), patch("metaPyScape.ProjectsApi", return_value=project_api), patch(
            "mtbsccli.cli._make_client"
        ):
            result = CliRunner().invoke(
                cli_module.cli,
                [
                    "convert2mztabm",
                    "project-id",
                    "featuretable-id",
                    "-f",
                    "output.mztab",
                ],
            )

        self.assertEqual(result.exit_code, 1)
        self.assertIn("Connection error: network timeout", result.output)


if __name__ == "__main__":
    unittest.main()
