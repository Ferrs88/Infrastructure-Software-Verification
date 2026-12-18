import time


class ResourceMetrics:
    def __init__(self, cpu, memory_mb):
        self.cpu = cpu
        self.memory_mb = memory_mb
        self.started = time.monotonic()
        self.samples = []
        self.count = 0
        self.peak = None
        self.cpu_seconds = None
        self.last_cpu = None
        self.last_time = None

    def record(self, stats, elapsed=None):
        elapsed = time.monotonic() - self.started if elapsed is None else elapsed
        memory = stats.get("memory_stats", {}).get("usage")
        cpu = stats.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage")
        if memory is None and cpu is None:
            return
        usage = round(memory / 1048576, 3) if memory is not None else None
        cores = None
        if cpu is not None:
            self.cpu_seconds = round(cpu / 1000000000, 6)
            if (
                self.last_cpu is not None
                and elapsed > self.last_time
                and cpu >= self.last_cpu
            ):
                cores = round(
                    (cpu - self.last_cpu) / 1000000000 / (elapsed - self.last_time), 4
                )
            self.last_cpu = cpu
            self.last_time = elapsed
        if usage is not None:
            self.peak = usage if self.peak is None else max(self.peak, usage)
        self.count += 1
        self.samples.append(
            {
                "elapsed_seconds": round(elapsed, 3),
                "memory_MB": usage,
                "cpu_cores": cores,
            }
        )
        self.samples = self.samples[-120:]

    def snapshot(self, include_samples=False):
        result = {
            "allocated_cpu": self.cpu,
            "memory_limit_MB": self.memory_mb,
            "sample_count": self.count,
            "sampled_peak_memory_MB": self.peak,
            "observed_cpu_seconds": self.cpu_seconds,
            "latest": self.samples[-1] if self.samples else None,
        }
        if include_samples:
            result["samples"] = self.samples.copy()
        return result
