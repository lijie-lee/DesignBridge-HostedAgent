import unittest
from unittest.mock import Mock, patch

from bridge.store import AzureTableJobStore


class AzureTableJobStoreTests(unittest.TestCase):
    @patch.dict(
        "os.environ",
        {"TABLE_STORAGE_ENDPOINT": "https://example.table.core.windows.net/"},
        clear=True,
    )
    @patch("azure.identity.DefaultAzureCredential")
    @patch("azure.data.tables.TableServiceClient")
    def test_managed_identity_uses_keyword_credential(
        self, table_service_client, default_credential
    ):
        credential = Mock()
        default_credential.return_value = credential

        AzureTableJobStore()

        table_service_client.assert_called_once_with(
            "https://example.table.core.windows.net/", credential=credential
        )


if __name__ == "__main__":
    unittest.main()