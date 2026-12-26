from uuid import uuid4

from factorix.application.data_sources import strict_explanation


def test_strict_explanation_uses_committed_samples_and_current_exact_origins():
    visible, factories, body, outcomes = {}, [], {"inputs": [], "coverage": "2/2"}, {}
    for name, power, rate in [("E01", 4500, 125), ("E02", 5200, 150)]:
        origin = uuid4()
        factory = {"origin_installation_id": str(origin), "key": name}
        for role, value, unit in [("power", power, "kW"), ("production_rate", rate, "t/h")]:
            sid = uuid4()
            factory[role + "_signal_id"] = str(sid)
            visible[str(sid)] = {
                "origin_id": origin,
                "point_id": sid,
                "label": role,
                "origin_label": name,
                "unit": unit,
            }
            key = name + "_" + role
            body[key] = value
            body["inputs"].append(dict(key=key, valid=True))
            outcomes[key] = {"quality": "GOOD", "source_time": "2026-01-01T12:00:00Z"}
        factories.append(factory)
    spec = {"mode": "multi_edge_summary", "factories": factories}

    def explain():
        return strict_explanation(spec, "specific_energy_rate", body, outcomes, visible)

    assert explain()["coverage"] == "2/2"
    assert [i["value"] for i in explain()["inputs"]] == [125, 4500, 150, 5200]
    body["inputs"][0].update(valid=False, reason="AGE_EXCEEDED")
    assert next(i for i in explain()["inputs"] if i["role"] == "power")["value"] is None
    wrong_origin = factories[0]["power_signal_id"]
    visible[wrong_origin]["origin_id"] = uuid4()
    assert explain() is None
    visible.pop(wrong_origin)
    assert explain() is None
