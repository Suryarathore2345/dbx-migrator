"""
src/utils/dependency_resolver.py
==================================
Dependency graph builder and resolver for migration ordering.

Uses NetworkX directed acyclic graph (DAG) to:
  - Build a dependency graph from ResourceDescriptors
  - Detect circular dependencies (raises DependencyError)
  - Return a topologically sorted migration order
  - Group resources into parallel-safe batches (same level in the DAG)

Example dependency graph for Unity Catalog:
    catalog → schema → table
                    → volume

Example for jobs:
    cluster_policy → cluster → job
"""

from __future__ import annotations

from typing import Dict, List, Set

try:
    import networkx as nx
    _HAS_NETWORKX = True
except ImportError:
    _HAS_NETWORKX = False

from src.exceptions import DependencyError
from src.models.migration import ResourceDescriptor
from src.utils.logging import get_logger

log = get_logger(__name__)

# Static dependency order by resource type (high-level)
# This is the default ordering when detailed dependency graphs
# are not built from actual resource metadata.
RESOURCE_TYPE_DEPENDENCIES: Dict[str, List[str]] = {
    "catalog": [],
    "schema": ["catalog"],
    "table": ["schema", "catalog"],
    "volume": ["schema", "catalog"],
    "instance_pool": [],
    "cluster_policy": [],
    "cluster": ["instance_pool", "cluster_policy"],
    "job": ["cluster"],
    "sql_warehouse": [],
    "query": ["sql_warehouse"],
    "alert": ["query"],
    "dashboard": ["query"],
    "notebook": [],
    "permission": ["catalog", "schema", "table", "cluster", "job"],
    "repo": [],
    "secret_scope": [],
}


class DependencyResolver:
    """
    Resolves migration ordering using a NetworkX DAG.

    Usage::

        resolver = DependencyResolver(resources)
        ordered = resolver.topological_order()     # flat ordered list
        batches = resolver.parallel_batches()      # list of safe-parallel groups
    """

    def __init__(self, resources: List[ResourceDescriptor]) -> None:
        self._resources = resources
        self._id_to_resource: Dict[str, ResourceDescriptor] = {
            r.resource_id: r for r in resources
        }
        self._graph = self._build_graph()

    def _build_graph(self):
        if not _HAS_NETWORKX:
            log.warning("networkx not installed – dependency resolution disabled")
            return None

        G = nx.DiGraph()
        for r in self._resources:
            G.add_node(r.resource_id, resource=r)

        for r in self._resources:
            for dep_id in r.dependencies:
                if dep_id in self._id_to_resource:
                    G.add_edge(dep_id, r.resource_id)  # dep must come first
                else:
                    log.warning(
                        f"Resource '{r.resource_name}' depends on '{dep_id}' "
                        "which is not in the migration set – dependency ignored"
                    )

        # Check for cycles
        if not nx.is_directed_acyclic_graph(G):
            cycles = list(nx.simple_cycles(G))
            raise DependencyError(
                f"Circular dependency detected in migration graph: {cycles}"
            )

        return G

    def topological_order(self) -> List[ResourceDescriptor]:
        """
        Return resources in an order where all dependencies come first.

        Falls back to original list order if networkx is unavailable.
        """
        if self._graph is None:
            return list(self._resources)

        ordered_ids = list(nx.topological_sort(self._graph))
        return [
            self._id_to_resource[rid]
            for rid in ordered_ids
            if rid in self._id_to_resource
        ]

    def parallel_batches(self) -> List[List[ResourceDescriptor]]:
        """
        Group resources into batches that can be executed in parallel.

        Each batch contains resources at the same topological depth –
        i.e., all their dependencies are in earlier batches.

        Returns:
            List of batches; resources within each batch are safe to migrate
            concurrently.
        """
        if self._graph is None:
            return [list(self._resources)]

        generations = list(nx.topological_generations(self._graph))
        batches = []
        for gen in generations:
            batch = [
                self._id_to_resource[rid]
                for rid in gen
                if rid in self._id_to_resource
            ]
            if batch:
                batches.append(batch)
        return batches

    def ancestors(self, resource_id: str) -> Set[str]:
        """Return all resource IDs that must be migrated before this one."""
        if self._graph is None:
            return set()
        return nx.ancestors(self._graph, resource_id)

    def descendants(self, resource_id: str) -> Set[str]:
        """Return all resource IDs that depend on this one."""
        if self._graph is None:
            return set()
        return nx.descendants(self._graph, resource_id)


def sort_resource_types(resource_types: List[str]) -> List[str]:
    """
    Sort a list of resource type strings according to the static dependency order.
    Resources with no dependencies come first; those depending on others come later.

    Uses a simple topological sort on RESOURCE_TYPE_DEPENDENCIES.
    """
    if not _HAS_NETWORKX:
        return resource_types

    import networkx as nx
    G = nx.DiGraph()
    for rt in resource_types:
        G.add_node(rt)
        for dep in RESOURCE_TYPE_DEPENDENCIES.get(rt, []):
            if dep in resource_types:
                G.add_edge(dep, rt)

    if not nx.is_directed_acyclic_graph(G):
        raise DependencyError("Circular dependency in resource type ordering")

    return [rt for rt in nx.topological_sort(G) if rt in resource_types]
