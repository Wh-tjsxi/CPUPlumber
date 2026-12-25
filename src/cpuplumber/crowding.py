from __future__ import annotations

from dataclasses import dataclass, replace

FULL_BELOW_IDLE_PCT = 10.0
OTHERS_AT_LEAST_PCT = 20.0
CROWDED_FROM_SHARE = 0.2


@dataclass(frozen=True)
class Sample:
    seconds: float
    cores: int
    cpu_idle_pct: float
    own_cpu: float
    swapping: bool

    @property
    def others_cpu(self) -> float:
        return max(0.0, self.cores * (100 - self.cpu_idle_pct) / 100 - self.own_cpu)

    @property
    def short_of_cpu(self) -> bool:
        return (
            self.cpu_idle_pct < FULL_BELOW_IDLE_PCT
            and self.others_cpu >= self.cores * OTHERS_AT_LEAST_PCT / 100
        )


@dataclass(frozen=True)
class Crowding:
    cpu_share: float
    others_cpu: float
    cores: int
    swap_share: float

    @property
    def crowded(self) -> bool:
        return max(self.cpu_share, self.swap_share) >= CROWDED_FROM_SHARE

    def describe(self) -> str:
        causes = []
        if self.cpu_share >= CROWDED_FROM_SHARE:
            causes.append(
                f"the CPU was full for {self.cpu_share:.0%} of the run, with other programs "
                f"using {self.others_cpu:.1f} of {self.cores} cores"
            )
        if self.swap_share >= CROWDED_FROM_SHARE:
            causes.append(f"the machine was swapping for {self.swap_share:.0%} of the run")
        return " and ".join(causes) or "no other program crowded the machine during the run"


def judge(samples: list[Sample], unseen_own_cpu: float = 0.0) -> Crowding | None:
    seen_s = sum(sample.seconds for sample in samples)
    if seen_s <= 0:
        return None
    samples = [replace(sample, own_cpu=sample.own_cpu + unseen_own_cpu) for sample in samples]
    short = [sample for sample in samples if sample.short_of_cpu]
    short_s = sum(sample.seconds for sample in short)
    others = sum(sample.others_cpu * sample.seconds for sample in short)
    return Crowding(
        cpu_share=short_s / seen_s,
        others_cpu=others / short_s if short_s else 0.0,
        cores=samples[-1].cores,
        swap_share=sum(sample.seconds for sample in samples if sample.swapping) / seen_s,
    )
