# Author: Juan-Louw Greyling <juanlouw.greyling@gmail.com>
"""Nearest-neighbour recommender implemented with Python's standard library.

The platform API only needs Euclidean distance and top-k ordering; NumPy and
scikit-learn are unnecessary runtime dependencies for this workload.
"""
import math


class Recommender:
    def __init__(self) -> None:
        self.items: list[tuple[float, ...]] = []
        self.labels: list[str] = []

    def fit(self, rows: list[list[float]], labels: list[str] | None = None) -> None:
        self.items = [tuple(float(value) for value in row) for row in rows]
        self.labels = labels or [str(i) for i in range(len(rows))]
        if len(self.labels) != len(self.items):
            raise ValueError("labels must match the number of rows")
        if self.items and len({len(row) for row in self.items}) != 1:
            raise ValueError("recommendation rows must have a consistent width")

    def recommend(self, query: list[float], k: int = 3) -> list[dict]:
        if not self.items:
            raise ValueError("fit() first")
        vector = tuple(float(value) for value in query)
        distances = [(math.dist(row, vector), index) for index, row in enumerate(self.items)]
        nearest = sorted(distances, key=lambda item: (item[0], item[1]))[:k]
        return [
            {"item": self.labels[index], "index": index, "distance": float(distance)}
            for distance, index in nearest
        ]
