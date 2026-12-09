import pytest

from korb.cel_eval import CelError, TemplateError, evaluate, render, render_params

POD = {"metadata": {"name": "p1", "namespace": "ns1", "labels": {"app": "a"}},
       "status": {"phase": "Pending"}}


def test_true_and_false():
    assert evaluate("target.status.phase == 'Pending'", POD) is True
    assert evaluate("target.status.phase == 'Running'", POD) is False


def test_fetch_results_by_name():
    assert evaluate("eps.all(s, size(s.endpoints) == 0)", POD, {"eps": [{"endpoints": []}]}) is True
    assert evaluate("eps.exists(s, size(s.endpoints) > 0)", POD, {"eps": [{"endpoints": [1]}]}) is True
    assert evaluate("size(ev) == 0", POD, {"ev": []}) is True


def test_has_and_in_macros():
    assert evaluate("has(target.metadata.labels) && 'app' in target.metadata.labels", POD) is True
    assert evaluate("has(target.spec)", POD) is False


def test_missing_field_is_error():
    with pytest.raises(CelError, match="no such member"):
        evaluate("target.spec.x == 1", POD)


def test_non_bool_result_is_error():
    with pytest.raises(CelError, match="bool"):
        evaluate("1 + 1", POD)


def test_syntax_error():
    with pytest.raises(CelError, match="syntax"):
        evaluate("target.a >", POD)


def test_reserved_target_name():
    with pytest.raises(CelError, match="reserved"):
        evaluate("true", POD, {"target": []})


def test_render_aliases_and_paths():
    assert render("{{target.namespace}}/{{target.name}}", POD) == "ns1/p1"
    assert render("app={{ target.metadata.labels.app }}", POD) == "app=a"
    assert render("plain", POD) == "plain"


def test_render_cluster_scoped_namespace_is_empty():
    assert render("[{{target.namespace}}]", {"metadata": {"name": "n"}}) == "[]"


def test_render_errors():
    with pytest.raises(TemplateError):
        render("{{target.metadata.nothing}}", POD)
    with pytest.raises(TemplateError):
        render("{{other.x}}", POD)
    with pytest.raises(TemplateError, match="scalar"):
        render("{{target.metadata.labels}}", POD)


def test_render_params_only_touches_strings():
    out = render_params({"as": "x", "namespace": "{{target.namespace}}", "tail_lines": 5}, POD)
    assert out == {"as": "x", "namespace": "ns1", "tail_lines": 5}
