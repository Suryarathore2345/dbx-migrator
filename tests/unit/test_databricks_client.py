"""
tests/unit/test_databricks_client.py
=======================================
Unit tests for DatabricksClient HTTP behaviour using responses mock.
"""

from __future__ import annotations

import pytest
import responses as rsps_lib

from src.api_clients.databricks_client import DatabricksClient
from src.exceptions import APIError, AuthenticationError, RateLimitError

BASE = "https://test.azuredatabricks.net"


@pytest.fixture
def client():
    return DatabricksClient(host=BASE, token="test-token", max_retries=0, timeout=5)


class TestDatabricksClientHTTP:

    @rsps_lib.activate
    def test_get_success(self, client):
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/clusters/list",
                     json={"clusters": [{"cluster_id": "abc"}]})
        result = client.get("/api/2.0/clusters/list")
        assert result["clusters"][0]["cluster_id"] == "abc"

    @rsps_lib.activate
    def test_post_success(self, client):
        rsps_lib.add(rsps_lib.POST, f"{BASE}/api/2.0/clusters/create",
                     json={"cluster_id": "new-cluster"}, status=200)
        result = client.post("/api/2.0/clusters/create", {"cluster_name": "test"})
        assert result["cluster_id"] == "new-cluster"

    @rsps_lib.activate
    def test_401_raises_authentication_error(self, client):
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/clusters/list",
                     status=401, body="Unauthorized")
        with pytest.raises(AuthenticationError):
            client.get("/api/2.0/clusters/list")

    @rsps_lib.activate
    def test_404_raises_api_error(self, client):
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/clusters/get",
                     json={"error_code": "RESOURCE_DOES_NOT_EXIST"}, status=404)
        with pytest.raises(APIError) as exc_info:
            client.get("/api/2.0/clusters/get")
        assert exc_info.value.status_code == 404

    @rsps_lib.activate
    def test_500_raises_api_error(self, client):
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/clusters/list",
                     status=500, body="Internal Server Error")
        with pytest.raises(APIError) as exc_info:
            client.get("/api/2.0/clusters/list")
        assert exc_info.value.status_code == 500

    @rsps_lib.activate
    def test_authorization_header_sent(self, client):
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/clusters/list", json={})
        client.get("/api/2.0/clusters/list")
        request = rsps_lib.calls[0].request
        assert request.headers["Authorization"] == "Bearer test-token"

    @rsps_lib.activate
    def test_empty_response_body_returns_dict(self, client):
        rsps_lib.add(rsps_lib.POST, f"{BASE}/api/2.0/clusters/delete",
                     status=200, body="")
        result = client.post("/api/2.0/clusters/delete", {"cluster_id": "abc"})
        assert result == {}


class TestPagination:

    @rsps_lib.activate
    def test_paginate_all_cursor(self):
        client = DatabricksClient(host=BASE, token="tok", max_retries=0)
        # First page
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/sql/queries",
                     json={"results": [{"id": "q1"}, {"id": "q2"}],
                           "next_page_token": "page2"})
        # Second page (no next token = last page)
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/sql/queries",
                     json={"results": [{"id": "q3"}]})

        all_results = client.paginate_all("/api/2.0/sql/queries", "results")
        assert len(all_results) == 3
        assert {r["id"] for r in all_results} == {"q1", "q2", "q3"}

    @rsps_lib.activate
    def test_paginate_all_single_page(self):
        client = DatabricksClient(host=BASE, token="tok", max_retries=0)
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/sql/queries",
                     json={"results": [{"id": "q1"}]})
        results = client.paginate_all("/api/2.0/sql/queries", "results")
        assert len(results) == 1

    @rsps_lib.activate
    def test_paginate_all_empty(self):
        client = DatabricksClient(host=BASE, token="tok", max_retries=0)
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/sql/queries",
                     json={"results": []})
        results = client.paginate_all("/api/2.0/sql/queries", "results")
        assert results == []

    @rsps_lib.activate
    def test_paginate_offset_stops_at_partial_page(self):
        client = DatabricksClient(host=BASE, token="tok", max_retries=0)
        # page_size=2, first page full, second page partial → stop
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/sql/dashboards",
                     json={"results": [{"id": "d1"}, {"id": "d2"}]})
        rsps_lib.add(rsps_lib.GET, f"{BASE}/api/2.0/sql/dashboards",
                     json={"results": [{"id": "d3"}]})

        all_pages = list(client.paginate_offset("/api/2.0/sql/dashboards", "results", page_size=2))
        flat = [item for page in all_pages for item in page]
        assert len(flat) == 3
