"""Immutable seed identities and positive inventory stacks."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Seed:
    name: str
    stars: int

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip() or self.name.strip() != self.name:
            raise ValueError("种子名称无效")
        if type(self.stars) is not int or self.stars < 0:
            raise ValueError("星级无效")

    def json(self):
        return {"name": self.name, "stars": self.stars}


@dataclass(frozen=True)
class Stack:
    seed: Seed
    count: int

    def __post_init__(self):
        if not isinstance(self.seed, Seed) or type(self.count) is not int or self.count < 1:
            raise ValueError("种子或数量无效")

    def json(self):
        return {**self.seed.json(), "count": self.count}
