import json
import unittest
from unittest.mock import MagicMock
from urllib.error import HTTPError

from scheduler import dispatch


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.opener = MagicMock()
        self.response = self.opener.open.return_value.__enter__.return_value
        self.token = "github_pat_mock_value"

    def test_only_main_railway_workflow(self):
        self.response.status = 200
        self.response.read.return_value = b'{"workflow_run_id": 101}'
        self.assertEqual(dispatch.dispatch(self.token, self.opener), 101)
        req = self.opener.open.call_args.args[0]
        self.assertEqual(req.full_url, dispatch.ENDPOINT)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), {"ref": "main", "inputs": {"origin": "railway"}})
        self.assertNotIn(self.token, req.full_url + req.data.decode())
        self.assertIsNone(dispatch.NoRedirect().redirect_request(req, None, 302, "", {}, "https://example.org"))

    def test_legacy_empty_response(self):
        self.response.status = 204
        self.assertIsNone(dispatch.dispatch(self.token, self.opener))

    def test_missing_or_classic_token_does_not_dispatch(self):
        for token in ("", "ghp_fake", "github_pat_x\nabc"):
            with self.assertRaises(RuntimeError):
                dispatch.dispatch(token, self.opener)
        self.opener.open.assert_not_called()

    def test_no_retry_and_no_secret_in_error(self):
        self.opener.open.side_effect = HTTPError(dispatch.ENDPOINT, 403, self.token, {}, None)
        with self.assertRaisesRegex(RuntimeError, "403") as error:
            dispatch.dispatch(self.token, self.opener)
        self.assertNotIn(self.token, str(error.exception))
        self.opener.open.assert_called_once()

    def test_unconfirmed_dispatch_is_an_error(self):
        self.response.status = 200
        self.response.read.return_value = b'{}'
        with self.assertRaises(RuntimeError):
            dispatch.dispatch(self.token, self.opener)
