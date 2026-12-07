"""The quality-scale record must cover every rule, each with a reason."""

from pathlib import Path

import yaml

QUALITY_SCALE = (
    Path(__file__).parent.parent / "custom_components" / "indra" / "quality_scale.yaml"
)

RULES = {
    "bronze": [
        "action-setup", "appropriate-polling", "brands", "common-modules",
        "config-flow", "config-flow-test-coverage", "dependency-transparency",
        "docs-actions", "docs-high-level-description",
        "docs-installation-instructions", "docs-removal-instructions",
        "entity-event-setup", "entity-unique-id", "has-entity-name",
        "runtime-data", "test-before-configure", "test-before-setup",
        "unique-config-entry",
    ],
    "silver": [
        "action-exceptions", "config-entry-unloading",
        "docs-configuration-parameters", "docs-installation-parameters",
        "entity-unavailable", "integration-owner", "log-when-unavailable",
        "parallel-updates", "reauthentication-flow", "test-coverage",
    ],
    "gold": [
        "devices", "diagnostics", "discovery", "discovery-update-info",
        "docs-data-update", "docs-examples", "docs-known-limitations",
        "docs-supported-devices", "docs-supported-functions",
        "docs-troubleshooting", "docs-use-cases", "dynamic-devices",
        "entity-category", "entity-device-class", "entity-disabled-by-default",
        "entity-translations", "exception-translations", "icon-translations",
        "reconfiguration-flow", "repair-issues", "stale-devices",
    ],
    "platinum": ["async-dependency", "inject-websession", "strict-typing"],
}
STATUSES = {"done", "todo", "exempt"}


def test_every_rule_has_a_status_and_a_reason() -> None:
    rules = yaml.safe_load(QUALITY_SCALE.read_text())["rules"]

    expected = {rule for tier in RULES.values() for rule in tier}
    assert set(rules) == expected
    for name, rule in rules.items():
        assert rule["status"] in STATUSES, name
        assert isinstance(rule.get("comment"), str) and rule["comment"].strip(), name
