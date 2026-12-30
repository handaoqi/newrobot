import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient


class AmapConfigurationTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.private = Path(folder.name) / "private.json"
        self.base = Path(folder.name) / "scene-map-config.json"
        self.base.write_text(json.dumps({"amap": {"enabled": False, "securityJsCode": "old-public-secret"},
            "satellite": {"tileUrl": "/map-tiles/esri/{z}/{y}/{x}"}}))
        env = patch.dict(os.environ, {"AMAP_CONFIGURATION_FILE": str(self.private), "SCENE_MAP_CONFIG_FILE": str(self.base),
            "AMAP_SECURITY_JS_CODE": "", "AMAP_SECURITY_JS_CODE_FILE": str(Path(folder.name)/"absent.key")})
        env.start()
        self.addCleanup(env.stop)
        self.client = APIClient()
        self.admin = get_user_model().objects.create_user(username="amap-admin", is_staff=True)
        self.url = "/api/map-services/amap/"
        self.public_url = "/api/map-services/scene-map-config/"
        self.payload = {"enabled": True, "key": "a"*32, "security_code": "b"*32}

    def test_login_is_required_and_public_configuration_never_contains_security_code(self):
        self.assertIn(self.client.put(self.url, self.payload, format="json").status_code, (401,403))
        self.client.force_authenticate(get_user_model().objects.create_user(username="map-readonly"))
        self.assertEqual(self.client.put(self.url, self.payload, format="json").status_code, 200)
        self.assertTrue(self.client.get(self.url).data["can_edit"])
        self.assertNotIn("old-public-secret", str(self.client.get(self.public_url).data))

    def test_save_is_private_and_runtime_configuration_survives_a_new_request(self):
        self.client.force_authenticate(self.admin)
        result = self.client.put(self.url, self.payload, format="json")
        self.assertEqual(result.status_code, 200, result.data)
        self.assertNotIn("b"*32, str(result.data))
        self.assertEqual(self.private.stat().st_mode & 0o777, 0o600)
        public = APIClient().get(self.public_url)
        self.assertTrue(public.data["amap"]["enabled"])
        self.assertEqual(public.data["amap"]["key"], "a"*32)
        self.assertNotIn("b"*32, str(public.data))
        self.assertEqual(public.data["satellite"]["tileUrl"], "/map-tiles/esri/{z}/{y}/{x}")
        self.assertEqual(public["Cache-Control"], "no-store")

    def test_blank_security_code_keeps_existing_secret_and_disable_keeps_credentials(self):
        self.client.force_authenticate(self.admin)
        self.client.put(self.url, self.payload, format="json")
        result = self.client.put(self.url, {"enabled": False, "key": "c"*32, "security_code": ""}, format="json")
        self.assertEqual(result.status_code, 200)
        private = json.loads(self.private.read_text())
        self.assertEqual(private["security_code"], "b"*32)
        self.assertFalse(private["enabled"])
        self.assertTrue(result.data["security_code_configured"])

    def test_invalid_key_and_missing_secret_cannot_enable_the_provider(self):
        self.client.force_authenticate(self.admin)
        for payload in [{"enabled": True,"key": "bad","security_code":"b"*32},
                        {"enabled":True,"key":"a"*32,"security_code":""}]:
            self.assertEqual(self.client.put(self.url,payload,format="json").status_code,400)
        self.assertFalse(self.private.exists())
