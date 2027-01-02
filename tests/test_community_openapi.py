"""Community operations have stable, distinct OpenAPI identifiers."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "software/server"))
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.community import draft_routes, publication_routes


class CommunityOpenApiTests(unittest.TestCase):
    def test_distinct_operations_and_unauthorized_requests(self):
        app = FastAPI()
        app.include_router(draft_routes.router)
        app.include_router(publication_routes.router)
        paths = app.openapi()["paths"]
        base = "/v1/teacher/classes/{class_id}/community-"
        expected = {("draft", "get"): "readCommunityDraft", ("draft", "put"): "saveCommunityDraft",
                    ("publication", "get"): "readCommunityPublication",
                    ("publication", "post"): "publishCommunityDraft"}
        with TestClient(app) as client:
            for (resource, method), operation_id in expected.items():
                self.assertEqual(paths[base + resource][method]["operationId"], operation_id)
                self.assertEqual(client.request(method, (base + resource).replace("{class_id}", "class-1")).status_code, 401)
        self.assertEqual(len(set(expected.values())), len(expected))
