from factorix.application.data_api.dashboards import _sources
from factorix.application.dashboards.documents import validate_structure


def test_global_alarm_widget_is_not_exportable_as_a_scoped_dashboard():
    doc = {"schema_version": 1, "widgets": [
        {"id": "w_alarm", "type": "alarm_summary", "layout": {"lg": {"x": 0, "y": 0, "w": 3, "h": 3}},
         "bindings": [], "options": {}}
    ]}
    normalized, issues = validate_structure(doc)
    assert normalized is not None and not issues
    assert _sources(normalized) is None
