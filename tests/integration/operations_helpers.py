import threading
from concurrent.futures import ThreadPoolExecutor


def user_headers(client, owner, role):
    credentials = {"email": f"{role}@example.com", "password": "only-for-test-users"}
    created = client.post("/api/v1/users", headers=owner, json={**credentials, "role": role})
    assert created.status_code == 201
    token = client.post(
        "/api/v1/auth/login", json={**credentials, "organization_slug": "acme"}
    ).json()
    return {"Authorization": f"Bearer {token['access_token']}"}


def race(*jobs):
    barrier = threading.Barrier(len(jobs))

    def run(job):
        barrier.wait(timeout=5)
        return job()

    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        return list(pool.map(run, jobs))


def action(client, headers, order, name, **extra):
    return client.post(
        f"/api/v1/orders/{order['id']}/{name}",
        headers=headers,
        json={"version": order["version"], **extra},
    )
