from pydantic import SecretStr

from invest_ai.presentation import charts
from invest_ai.presentation.access import access_code_ok
from invest_ai.presentation.format import method_label
from tests.unit.presentation.views import make_view


def test_football_field_has_a_bar_and_base_marker_per_method_and_a_price_line() -> None:
    result = make_view().run.to_json()
    ok = [m for m in result["methods"] if m["status"] == "ok"]

    fig = charts.football_field(result)

    assert fig is not None
    bars, markers = fig.data
    assert list(bars.y) == [method_label(m["method"]) for m in ok]
    assert list(bars.base) == [m["low"] for m in ok]
    assert [b + w for b, w in zip(bars.base, bars.x, strict=True)] == [m["high"] for m in ok]
    assert list(markers.x) == [m["base"] for m in ok]
    assert fig.layout.shapes[0].x0 == result["price"]  # the price line
    assert fig.layout.annotations[0].text == "Price $70.00"
    assert fig.layout.showlegend is False


def test_football_field_dark_theme_uses_its_own_steps() -> None:
    result = make_view().run.to_json()
    light, dark = charts.football_field(result), charts.football_field(result, dark=True)

    assert light is not None and dark is not None
    assert light.data[0].marker.color == charts.LIGHT.series
    assert dark.data[0].marker.color == charts.DARK.series


def test_no_figure_without_methods() -> None:
    assert charts.football_field(make_view("ANT", sic=7372).run.to_json()) is None


def test_heatmap_outlines_the_base_cell_and_marks_gaps() -> None:
    sensitivity = {
        "wacc": [0.07, 0.08, 0.09],
        "g_terminal": [0.02, 0.025, 0.03],
        "values": [[50.0, 55.0, None], [45.0, 48.0, 52.0], [40.0, 43.0, 46.0]],
    }

    fig = charts.sensitivity_heatmap(sensitivity, base_wacc=0.08, base_g=0.025)

    rect = fig.layout.shapes[0]
    assert (rect.x0, rect.x1, rect.y0, rect.y1) == (0.5, 1.5, 0.5, 1.5)
    texts = [a.text for a in fig.layout.annotations]
    assert texts.count("—") == 1 and "$48.00" in texts
    # Light ink on the darkest (highest) cell, dark ink on the lightest.
    by_text = {a.text: a.font.color for a in fig.layout.annotations}
    assert by_text["$55.00"] == "#ffffff" and by_text["$40.00"] == "#191919"


def test_access_code() -> None:
    code = SecretStr("open sesame")

    assert access_code_ok("open sesame", code)
    assert access_code_ok("  open sesame ", code)
    assert not access_code_ok("open", code)
    assert not access_code_ok("", code)
    assert not access_code_ok("anything", None)
    assert not access_code_ok("", SecretStr(""))


def test_charts_make_room_for_their_axis_labels() -> None:
    # A fixed narrow margin clipped method names such as "DCF" in the app.
    fig = charts.football_field(make_view().run.to_json())
    heatmap = charts.sensitivity_heatmap(
        {"wacc": [0.07, 0.08], "g_terminal": [0.02, 0.03], "values": [[50.0, 55.0], [45.0, 48.0]]},
        0.08,
        0.02,
    )

    for figure in (fig, heatmap):
        assert figure is not None
        assert figure.layout.yaxis.automargin is True
        assert figure.layout.xaxis.automargin is True
