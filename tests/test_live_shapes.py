import json
import unittest

from playnext.core import parse_appdetails
from playnext.steam import SteamError, check_url


class LiveShapeTests(unittest.TestCase):
    def test_entities_in_descriptions_are_decoded(self):
        body = json.dumps({"620": {"success": True, "data": {
            "type": "game", "name": "X", "is_free": False,
            "short_description": "The &quot;Testing&quot; &amp; more",
            "genres": [{"id": "1", "description": "Action &amp; Adventure"}],
        }}}).encode()
        details = parse_appdetails(body, 620)
        self.assertEqual(details.short_description, 'The "Testing" & more')
        self.assertEqual(details.genres, ["Action & Adventure"])

    def test_current_steam_image_hosts_are_allowed(self):
        check_url("https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/header.jpg")
        check_url("https://cdn.akamai.steamstatic.com/steam/apps/620/header.jpg")
        for bad in ("https://evil.example/steamstatic.com", "https://steamstatic.com.evil.example/x"):
            with self.assertRaises(SteamError):
                check_url(bad)


if __name__ == "__main__":
    unittest.main()
