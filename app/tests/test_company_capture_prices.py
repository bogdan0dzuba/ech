from echo_api import page_capture


def capture(html):
    return page_capture.capture("https://example.org/prices", 200, html)


def test_pre_keeps_lines_separate():
    page = capture("<h2>Партнерам</h2><pre>Монтаж 500 ₽\nОбслуживание 700 ₽</pre>")
    assert [b["text"] for b in page["blocks"]] == ["Монтаж 500 ₽", "Обслуживание 700 ₽"]


def test_adjacent_spans_do_not_glue_numbers():
    page = capture("<p><span>12</span><span>500 ₽</span></p>")
    assert page["blocks"][0]["text"] == "12 500 ₽"


def test_adjacent_emphasis_does_not_glue_numbers_or_split_words():
    page = capture("<p><b>12</b><b>500 ₽</b></p><p>Мон<b>таж</b></p>")
    assert [b["text"] for b in page["blocks"]] == ["12 500 ₽", "Монтаж"]


def test_table_cells_remain_distinct():
    page = capture("<table><tr><td>12</td><td>500 ₽</td></tr></table>")
    assert [b["text"] for b in page["blocks"]] == ["12", "500 ₽"]
    assert page["blocks"][0]["row"] == page["blocks"][1]["row"]


def test_pre_break_tag_separates_prices():
    page = capture("<pre>Монтаж 500 ₽<br>Обслуживание 700 ₽</pre>")
    assert [b["text"] for b in page["blocks"]] == ["Монтаж 500 ₽", "Обслуживание 700 ₽"]


def test_adjacent_spans_keep_distinct_amounts():
    page = capture("<p><span>500 ₽</span><span>700 ₽</span></p>")
    assert page["blocks"][0]["text"] == "500 ₽ 700 ₽"
