def test_demo_page_is_available(client):
    response = client.get("/demo")

    assert response.status_code == 200
    assert "Run order workflow" in response.text
    assert "Order Control" in response.text


def test_last_item_demo_loads_its_client(client):
    page = client.get("/demo")
    assert 'id="run-race"' in page.text
    assert 'src="/demo/operations.js"' in page.text
    script = client.get("/demo/operations.js")
    assert script.status_code == 200
    assert "Promise.allSettled" in script.text
