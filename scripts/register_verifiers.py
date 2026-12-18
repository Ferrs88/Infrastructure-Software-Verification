from client import client_from_env


def main():
    admin = client_from_env(admin=True)
    verifiers = [
        ("tlc", "dev"),
        ("apalache", "0.58.3"),
        ("tlaps", "1.6.0-pre"),
        ("quint", "0.32.0"),
    ]
    for name, version in verifiers:
        result = admin.request(
            "/api/v1/admin/verifiers",
            {
                "name": name,
                "version": version,
                "image": f"verification/{name}:{version}",
                "platforms": ["linux/amd64", "linux/arm64"],
                "max_cpu": 8,
                "max_memory_mb": 16384,
                "max_timeout_seconds": 3600,
            },
        )
        print(result["name"], result["version"], result["id"])


if __name__ == "__main__":
    main()
