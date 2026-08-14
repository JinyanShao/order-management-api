def test_demo_page_is_available(client):
    response = client.get("/demo")

    assert response.status_code == 200
    assert "Run order workflow" in response.text
    assert "Order Control" in response.text
