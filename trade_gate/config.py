"""Configuration: where rules, state and data come from. Nothing is hard-coded to a machine path.

Resolution order for each setting: environment variable, then the JSON file named by
TRADE_GATE_CONFIG (or ./config.json if present), then the default.

  TRADE_GATE_RULES   path to rules.json            (default: rules.json next to this repo)
  TRADE_GATE_STATE   state dir (ledger, log, lock) (default: ./state)
  TRADE_GATE_SOURCE  "mock" or "command"           (default: mock)
  TRADE_GATE_SNAPSHOT path to a mock snapshot      (default: examples/snapshot.json)
  TRADE_GATE_GET_CMD   command used for signed read-only GETs (source=command)
  TRADE_GATE_ORDER_CMD command used to place an approved order

Credentials are never read here. Your own GET/order commands handle authentication.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@dataclass
class Config:
    rules_path: str
    state_dir: str
    source: str = "mock"
    snapshot_path: str = os.path.join(ROOT, "examples", "snapshot.json")
    get_command: str = ""
    order_command: str = ""


def load_config(path: Optional[str] = None, env=None) -> Config:
    env = os.environ if env is None else env
    file_cfg = {}
    path = path or env.get("TRADE_GATE_CONFIG") or (os.path.join(os.getcwd(), "config.json")
                                                     if os.path.exists(os.path.join(os.getcwd(), "config.json")) else None)
    if path:
        with open(path) as fh:
            file_cfg = json.load(fh)

    def pick(env_key, key, default):
        return env.get(env_key) or file_cfg.get(key) or default

    return Config(
        rules_path=pick("TRADE_GATE_RULES", "rules_path", os.path.join(ROOT, "rules.json")),
        state_dir=os.path.abspath(pick("TRADE_GATE_STATE", "state_dir", os.path.join(os.getcwd(), "state"))),
        source=pick("TRADE_GATE_SOURCE", "source", "mock"),
        snapshot_path=pick("TRADE_GATE_SNAPSHOT", "snapshot_path", os.path.join(ROOT, "examples", "snapshot.json")),
        get_command=pick("TRADE_GATE_GET_CMD", "get_command", ""),
        order_command=pick("TRADE_GATE_ORDER_CMD", "order_command", ""),
    )


def load_rules(path: str) -> dict:
    with open(path) as fh:
        return json.load(fh)
