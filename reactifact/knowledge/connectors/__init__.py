"""Built-in source connectors and their protocols."""

from .azure import AzureBlobConnector
from .base import Connector, ListingConnector, has_listing
from .confluence import ConfluenceConnector
from .filesystem import FilesystemConnector
from .gcs import GcsConnector
from .gitlab import GitLabConnector
from .http import HttpConnector
from .memory import InMemoryConnector
from .s3 import S3Connector

__all__ = [
    "AzureBlobConnector",
    "ConfluenceConnector",
    "Connector",
    "FilesystemConnector",
    "GcsConnector",
    "GitLabConnector",
    "HttpConnector",
    "InMemoryConnector",
    "ListingConnector",
    "S3Connector",
    "has_listing",
]
