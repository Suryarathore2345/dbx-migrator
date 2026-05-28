"""
tests/unit/test_cloud_transformer.py
=====================================
Unit tests for CloudTransformer — all pure functions, no API calls.
"""

import pytest
from src.transformers.cloud_transformer import CloudTransformer


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def aws_to_azure():
    return CloudTransformer(
        node_type_map={"m5.xlarge": "Standard_D4s_v3", "r5.2xlarge": "Standard_E8s_v3"},
        storage_map={"alef-bigdata-ireland": "alef-bigdata-production"},
        target_adls_account="dlsbgnprod",
        direction="aws_to_azure",
    )


@pytest.fixture
def azure_to_aws():
    return CloudTransformer(
        node_type_map={"Standard_D4s_v3": "m5.xlarge"},
        storage_map={"alef-bigdata-production": "alef-bigdata-ireland"},
        direction="azure_to_aws",
    )


# ---------------------------------------------------------------------------
# Storage path conversion
# ---------------------------------------------------------------------------

class TestStoragePathConversion:

    def test_s3_to_adls_basic(self, aws_to_azure):
        result = aws_to_azure.convert_storage_path("s3://alef-bigdata-ireland/raw/events")
        assert result == "abfss://alef-bigdata-production@dlsbgnprod.dfs.core.windows.net/raw/events"

    def test_s3_to_adls_no_subpath(self, aws_to_azure):
        result = aws_to_azure.convert_storage_path("s3://alef-bigdata-ireland")
        assert result.startswith("abfss://alef-bigdata-production@dlsbgnprod")

    def test_s3_unmapped_bucket(self, aws_to_azure):
        # Unmapped bucket: name preserved as container name
        result = aws_to_azure.convert_storage_path("s3://other-bucket/data")
        assert "other-bucket" in result

    def test_adls_to_s3(self, azure_to_aws):
        result = azure_to_aws.convert_storage_path(
            "abfss://alef-bigdata-production@dlsbgnprod.dfs.core.windows.net/raw/events"
        )
        assert result == "s3://alef-bigdata-ireland/raw/events"

    def test_passthrough_non_cloud_path(self, aws_to_azure):
        path = "/dbfs/tmp/myfile.csv"
        assert aws_to_azure.convert_storage_path(path) == path

    def test_empty_path(self, aws_to_azure):
        assert aws_to_azure.convert_storage_path("") == ""


# ---------------------------------------------------------------------------
# Node type mapping
# ---------------------------------------------------------------------------

class TestNodeTypeMapping:

    def test_known_mapping(self, aws_to_azure):
        assert aws_to_azure.map_node_type("m5.xlarge") == "Standard_D4s_v3"

    def test_unknown_node_type_passthrough(self, aws_to_azure):
        # Unknown type should return original value with a warning (not raise)
        result = aws_to_azure.map_node_type("z99.huge")
        assert result == "z99.huge"

    def test_reverse_mapping(self, azure_to_aws):
        # Standard_L8as_v3 maps unambiguously to i3.2xlarge in the default reverse map
        result = azure_to_aws.map_node_type("Standard_L8as_v3")
        assert result == "i3.2xlarge"


# ---------------------------------------------------------------------------
# Cluster transformation
# ---------------------------------------------------------------------------

class TestClusterTransform:

    def test_removes_aws_attributes(self, aws_to_azure):
        cluster = {
            "cluster_id": "abc123",
            "cluster_name": "my-cluster",
            "node_type_id": "m5.xlarge",
            "aws_attributes": {"availability": "SPOT"},
            "custom_tags": {"OrcaScan": "true", "env": "prod"},
        }
        result = aws_to_azure.transform_cluster(cluster)
        assert "aws_attributes" not in result
        assert "azure_attributes" in result
        assert "cluster_id" not in result            # runtime field stripped
        assert "OrcaScan" not in result["custom_tags"]  # forbidden tag removed
        assert result["custom_tags"]["env"] == "prod"  # legitimate tag kept

    def test_remaps_node_type(self, aws_to_azure):
        cluster = {"cluster_name": "test", "node_type_id": "m5.xlarge"}
        result = aws_to_azure.transform_cluster(cluster)
        assert result["node_type_id"] == "Standard_D4s_v3"

    def test_remaps_driver_node_type(self, aws_to_azure):
        cluster = {
            "cluster_name": "test",
            "node_type_id": "m5.xlarge",
            "driver_node_type_id": "r5.2xlarge",
        }
        result = aws_to_azure.transform_cluster(cluster)
        assert result["driver_node_type_id"] == "Standard_E8s_v3"

    def test_removes_azure_attributes_for_reverse(self, azure_to_aws):
        cluster = {
            "cluster_name": "test",
            "node_type_id": "Standard_D4s_v3",
            "azure_attributes": {"availability": "SPOT_WITH_FALLBACK_AZURE"},
        }
        result = azure_to_aws.transform_cluster(cluster)
        assert "azure_attributes" not in result
        assert "aws_attributes" in result

    def test_strips_all_runtime_fields(self, aws_to_azure):
        cluster = {
            "cluster_name": "test",
            "node_type_id": "m5.xlarge",
            "cluster_id": "abc",
            "state": "RUNNING",
            "creator_user_name": "user@domain.com",
            "spark_context_id": 12345,
        }
        result = aws_to_azure.transform_cluster(cluster)
        for field in ("cluster_id", "state", "creator_user_name", "spark_context_id"):
            assert field not in result


# ---------------------------------------------------------------------------
# Cluster policy transformation
# ---------------------------------------------------------------------------

class TestClusterPolicyTransform:

    def test_remaps_node_type_in_policy_definition(self, aws_to_azure):
        import json
        definition = {
            "node_type_id": {
                "type": "allowlist",
                "values": ["m5.xlarge", "r5.2xlarge"],
                "defaultValue": "m5.xlarge",
            }
        }
        policy = {
            "policy_id": "p123",
            "name": "My Policy",
            "definition": json.dumps(definition),
        }
        result = aws_to_azure.transform_cluster_policy(policy)
        parsed = json.loads(result["definition"])
        assert "Standard_D4s_v3" in parsed["node_type_id"]["values"]
        assert parsed["node_type_id"]["defaultValue"] == "Standard_D4s_v3"
        assert "policy_id" not in result

    def test_strips_aws_attributes_from_policy(self, aws_to_azure):
        import json
        definition = {
            "aws_attributes.availability": {
                "type": "fixed",
                "value": "SPOT",
            }
        }
        policy = {"name": "Test", "definition": json.dumps(definition)}
        result = aws_to_azure.transform_cluster_policy(policy)
        parsed = json.loads(result["definition"])
        assert "aws_attributes.availability" not in parsed


# ---------------------------------------------------------------------------
# Table / Volume transformation
# ---------------------------------------------------------------------------

class TestTableTransform:

    def test_converts_external_table_location(self, aws_to_azure):
        table = {
            "catalog_name": "main",
            "schema_name": "alefdatalakeproduction",
            "name": "events",
            "table_type": "EXTERNAL",
            "storage_location": "s3://alef-bigdata-ireland/delta/events",
            "data_source_format": "DELTA",
        }
        result = aws_to_azure.transform_table(table)
        assert result["storage_location"].startswith("abfss://")

    def test_managed_table_no_location_change(self, aws_to_azure):
        table = {
            "catalog_name": "main",
            "schema_name": "prod",
            "name": "managed_tbl",
            "table_type": "MANAGED",
            "storage_location": "",
        }
        result = aws_to_azure.transform_table(table)
        assert result["storage_location"] == ""

    def test_volume_location_converted(self, aws_to_azure):
        vol = {
            "catalog_name": "main",
            "schema_name": "prod",
            "name": "raw_vol",
            "volume_type": "EXTERNAL",
            "storage_location": "s3://alef-bigdata-ireland/volumes/raw",
        }
        result = aws_to_azure.transform_volume(vol)
        assert "abfss://" in result["storage_location"]
