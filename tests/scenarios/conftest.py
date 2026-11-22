"""Scenario fixtures: the whole platform over the shared moto table."""

from typing import Any

import boto3
import pytest
from harness import BUCKET, FakeGitHub, Platform, Queue

from envplat_backend.service import EnvironmentService
from envplat_backend.store import Store


@pytest.fixture
def platform(store: Store, service: EnvironmentService, clock: Any) -> Platform:
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket=BUCKET)
    return Platform(store, service, FakeGitHub(clock), Queue(), s3, clock)
