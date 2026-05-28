"""
tests/unit/test_dependency_resolver.py
========================================
Tests for DependencyResolver DAG ordering.
Skips tests gracefully if networkx is not installed.
"""

import pytest

try:
    import networkx  # noqa: F401
    HAS_NX = True
except ImportError:
    HAS_NX = False

from src.models.migration import ResourceDescriptor, ResourceType
from src.utils.dependency_resolver import DependencyResolver
from src.exceptions import DependencyError


def make_resource(rid, name, deps=None, rtype=ResourceType.NOTEBOOK):
    return ResourceDescriptor(
        resource_type=rtype,
        resource_id=rid,
        resource_name=name,
        dependencies=deps or [],
    )


@pytest.mark.skipif(not HAS_NX, reason="networkx not installed")
class TestDependencyResolver:

    def test_no_dependencies_any_order(self):
        resources = [
            make_resource("a", "A"),
            make_resource("b", "B"),
            make_resource("c", "C"),
        ]
        resolver = DependencyResolver(resources)
        ordered = resolver.topological_order()
        assert {r.resource_id for r in ordered} == {"a", "b", "c"}

    def test_linear_chain_ordered_correctly(self):
        a = make_resource("a", "A")
        b = make_resource("b", "B", deps=["a"])
        c = make_resource("c", "C", deps=["b"])
        resolver = DependencyResolver([c, b, a])  # intentionally shuffled
        ordered = resolver.topological_order()
        ids = [r.resource_id for r in ordered]
        assert ids.index("a") < ids.index("b") < ids.index("c")

    def test_diamond_dependency(self):
        # a → b, a → c, b → d, c → d
        a = make_resource("a", "A")
        b = make_resource("b", "B", deps=["a"])
        c = make_resource("c", "C", deps=["a"])
        d = make_resource("d", "D", deps=["b", "c"])
        resolver = DependencyResolver([d, c, b, a])
        ordered = resolver.topological_order()
        ids = [r.resource_id for r in ordered]
        assert ids.index("a") < ids.index("b")
        assert ids.index("a") < ids.index("c")
        assert ids.index("b") < ids.index("d")
        assert ids.index("c") < ids.index("d")

    def test_circular_dependency_raises(self):
        a = make_resource("a", "A", deps=["b"])
        b = make_resource("b", "B", deps=["a"])
        with pytest.raises(DependencyError, match="Circular"):
            DependencyResolver([a, b])

    def test_missing_dependency_ignored_with_warning(self):
        # b depends on "missing" which is not in the resource list
        b = make_resource("b", "B", deps=["missing"])
        resolver = DependencyResolver([b])
        ordered = resolver.topological_order()
        assert len(ordered) == 1

    def test_parallel_batches_independent_nodes(self):
        a = make_resource("a", "A")
        b = make_resource("b", "B")
        resolver = DependencyResolver([a, b])
        batches = resolver.parallel_batches()
        # Both should be in the same batch (no dependencies between them)
        assert len(batches) == 1
        assert len(batches[0]) == 2

    def test_parallel_batches_two_levels(self):
        a = make_resource("a", "A")
        b = make_resource("b", "B", deps=["a"])
        resolver = DependencyResolver([a, b])
        batches = resolver.parallel_batches()
        assert len(batches) == 2
        assert batches[0][0].resource_id == "a"
        assert batches[1][0].resource_id == "b"

    def test_ancestors_and_descendants(self):
        a = make_resource("a", "A")
        b = make_resource("b", "B", deps=["a"])
        c = make_resource("c", "C", deps=["b"])
        resolver = DependencyResolver([a, b, c])
        assert "a" in resolver.ancestors("c")
        assert "b" in resolver.ancestors("c")
        assert "c" in resolver.descendants("a")
        assert "b" in resolver.descendants("a")
