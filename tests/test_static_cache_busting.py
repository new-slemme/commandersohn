import os
import unittest
from urllib.parse import parse_qs, urlparse

import app


class StaticCacheBustingTests(unittest.TestCase):
    def _version(self, **values):
        with app.app.test_request_context():
            url = app.url_for("static", **values)
        return parse_qs(urlparse(url).query).get("v", [None])[0]

    def test_version_tracks_file_content_not_hand_written_tag(self):
        stamp = str(int(os.path.getmtime(os.path.join(app.app.static_folder, "css", "base.css"))))

        self.assertEqual(self._version(filename="css/base.css"), stamp)
        self.assertEqual(self._version(filename="css/base.css", v="landscape2"), stamp)

    def test_missing_file_keeps_url_usable(self):
        self.assertIsNone(self._version(filename="css/does-not-exist.css"))


if __name__ == "__main__":
    unittest.main()
