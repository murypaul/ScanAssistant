"""Nombre de fils d'OpenCV, réglage global au processus."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import cv2

_MIN_THREADS = 2
_MAX_THREADS = 4  # au-delà, des rendus simultanés se gênent et sont plus lents qu'à deux fils


def usable_cpus() -> int:
    """Fils matériels utilisables par ce processus."""
    try:
        return len(os.sched_getaffinity(0))  # Linux : respecte une affinité réduite
    except (AttributeError, OSError):
        return os.cpu_count() or _MIN_THREADS


def default_threads() -> int:
    """Environ les coeurs physiques (la moitié des fils matériels), borné."""
    return max(_MIN_THREADS, min(_MAX_THREADS, usable_cpus() // 2))


@contextmanager
def opencv_threads(count: int) -> Iterator[None]:
    """Impose `count` fils le temps d'un calcul, puis remet le réglage précédent :
    une étape exécutée dans le processus de l'application ne le laisse pas changé."""
    before = cv2.getNumThreads()
    cv2.setNumThreads(count)
    try:
        yield
    finally:
        cv2.setNumThreads(before)
