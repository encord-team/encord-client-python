from encord.objects.html_node import HtmlNode, HtmlRange


def _range(end_offset: int) -> HtmlRange:
    return HtmlRange(
        start=HtmlNode(xpath="/html/body/p[1]/text()", offset=3),
        end=HtmlNode(xpath="/html/body/p[2]/text()", offset=end_offset),
    )


def test_html_range_is_hashable() -> None:
    assert hash(_range(8)) == hash(_range(8))
    assert {_range(8), _range(8), _range(9)} == {_range(8), _range(9)}
