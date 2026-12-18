import json
import time
from pathlib import Path


def allocate(directory):
    started_at = time.time()
    blocks = []
    for i in range(320):
        block = bytearray(1048576)
        for page in range(0, len(block), 4096):
            block[page] = 1
        blocks.append(block)
        if (i + 1) % 16 == 0:
            (directory / "progress.json").write_text(
                json.dumps(
                    {
                        "stage": "memory_experiment",
                        "allocated_MB": i + 1,
                        "started_at": started_at,
                    }
                )
            )
            time.sleep(0.2)
    time.sleep(3)
    (directory / "result.json").write_text(
        json.dumps(
            {
                "status": "succeeded",
                "method": "resource_experiment",
                "summary": "Allocated and held 320 MB of memory. This is not a formal verification result.",
                "metrics": {"allocated_MB": 320},
            }
        )
    )


if __name__ == "__main__":
    allocate(Path("/job"))
