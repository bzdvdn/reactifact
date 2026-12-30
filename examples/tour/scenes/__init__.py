"""One module per tour scene; the CLI and tests import only these entry points."""

from .catalog import run_catalog_scene
from .conflicts import run_conflicts
from .durable import run_durable
from .events import run_events
from .experiment import run_experiment_scene
from .flow_wiring import run_flow_wiring
from .hitl import run_hitl
from .keyed_resources import run_keyed_resources
from .knowledge import run_knowledge_scene
from .map_reduce import run_map_reduce_scene
from .memory import run_memory_scene
from .model import run_model
from .quarantine import run_quarantine_scene
from .reactive import run_reactive
from .replay import run_replay_scene
from .resilience import run_resilience
from .scenario import run_scenario_scene
from .state import run_state
from .subflow import run_subflow_scene
from .swarm import run_swarm_scene
from .time_travel import run_time_travel
from .validate import run_validate_scene

__all__ = [
    "run_catalog_scene",
    "run_conflicts",
    "run_durable",
    "run_events",
    "run_experiment_scene",
    "run_flow_wiring",
    "run_hitl",
    "run_keyed_resources",
    "run_knowledge_scene",
    "run_map_reduce_scene",
    "run_memory_scene",
    "run_model",
    "run_quarantine_scene",
    "run_reactive",
    "run_replay_scene",
    "run_resilience",
    "run_scenario_scene",
    "run_state",
    "run_subflow_scene",
    "run_swarm_scene",
    "run_time_travel",
    "run_validate_scene",
]
