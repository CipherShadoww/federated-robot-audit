"""Simulated 2-D world: arenas with circular obstacles, ray-cast range sensors, an expert
"teacher" policy, and robot motion.

Sensor -> inference -> action:
  sensors  : 5 range rays (-60..+60 deg) + bearing/distance to the robot's current target
  inference: the robot's local MLP maps the 8-d feature vector to one of 4 actions
  action   : forward / turn_left / turn_right / stop, applied to the robot's pose

Learning signal: imitation learning. In simulation an expert policy can label any state
(like a human demonstrator). Robots label the states THEY visit (DAgger-style) plus extra
sampled states, and train on that local data. Raw data never leaves the robot.

Non-IID data: every robot lives in a different arena (obstacle density, how often targets
are nearby), so each robot's label distribution is different, which is the realistic
federated setting.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

ACTIONS = ["forward", "turn_left", "turn_right", "stop"]
NUM_ACTIONS = len(ACTIONS)
RAY_ANGLES = np.deg2rad([-60.0, -30.0, 0.0, 30.0, 60.0])  # positive = counter-clockwise = left
MAX_RANGE = 3.0
NUM_FEATURES = 8
TARGET_SCALE = 5.0

# Expert thresholds (world units / radians)
REACH_DIST = 0.6
FRONT_CLEAR = 0.9
SIDE_CLEAR = 0.6
HEADING_TOL = 0.3

STEP_LEN = 0.3
TURN_RATE = 0.35


def wrap_angle(a: float) -> float:
    return (a + math.pi) % (2 * math.pi) - math.pi


@dataclass
class Arena:
    obstacles: np.ndarray  # (k, 3): x, y, radius
    size: float = 10.0

    @staticmethod
    def generate(rng: np.random.Generator, n_obstacles: int, size: float = 10.0,
                 r_range: tuple[float, float] = (0.4, 0.9)) -> "Arena":
        obs = []
        tries = 0
        while len(obs) < n_obstacles and tries < 2000:
            tries += 1
            r = rng.uniform(*r_range)
            x, y = rng.uniform(r + 0.5, size - r - 0.5, size=2)
            if all(math.hypot(x - ox, y - oy) > r + orr + 0.6 for ox, oy, orr in obs):
                obs.append((x, y, r))
        return Arena(np.array(obs, dtype=np.float64).reshape(-1, 3), size)

    def is_free(self, p: np.ndarray, margin: float = 0.15) -> bool:
        if not (margin <= p[0] <= self.size - margin and margin <= p[1] <= self.size - margin):
            return False
        if len(self.obstacles) == 0:
            return True
        d = np.hypot(self.obstacles[:, 0] - p[0], self.obstacles[:, 1] - p[1])
        return bool(np.all(d > self.obstacles[:, 2] + margin))

    def random_free_point(self, rng: np.random.Generator, margin: float = 0.3) -> np.ndarray:
        for _ in range(10_000):
            p = rng.uniform(margin, self.size - margin, size=2)
            if self.is_free(p, margin):
                return p
        raise RuntimeError("arena has no free space")

    def raycast(self, pos: np.ndarray, angle: float) -> float:
        """Distance from pos along `angle` to the nearest wall/obstacle, capped at MAX_RANGE."""
        dx, dy = math.cos(angle), math.sin(angle)
        best = MAX_RANGE
        # walls
        for comp, d, lo, hi in ((pos[0], dx, 0.0, self.size), (pos[1], dy, 0.0, self.size)):
            if d > 1e-9:
                best = min(best, (hi - comp) / d)
            elif d < -1e-9:
                best = min(best, (lo - comp) / d)
        # circles: |p + t*u - c|^2 = r^2
        for cx, cy, r in self.obstacles:
            ox, oy = cx - pos[0], cy - pos[1]
            proj = ox * dx + oy * dy
            if proj <= 0:
                continue
            perp2 = ox * ox + oy * oy - proj * proj
            if perp2 < r * r:
                t = proj - math.sqrt(r * r - perp2)
                if 0 <= t < best:
                    best = t
        return max(0.0, best)

    def to_json(self) -> dict:
        return {"size": self.size, "obstacles": [[round(float(v), 3) for v in o] for o in self.obstacles]}


def features(arena: Arena, pos: np.ndarray, heading: float, target: np.ndarray) -> np.ndarray:
    rays = np.array([arena.raycast(pos, heading + a) for a in RAY_ANGLES]) / MAX_RANGE
    vec = target - pos
    bearing = wrap_angle(math.atan2(vec[1], vec[0]) - heading)
    dist = min(float(np.hypot(*vec)) / TARGET_SCALE, 1.0)
    return np.array([*np.clip(rays, 0, 1), math.sin(bearing), math.cos(bearing), dist], dtype=np.float32)


def analyse(feat: np.ndarray) -> tuple[str, str]:
    """Expert teacher. Returns (trigger, expert_action). The trigger explains WHY."""
    rays = feat[:5].astype(np.float64) * MAX_RANGE
    bearing = math.atan2(float(feat[5]), float(feat[6]))
    dist = float(feat[7]) * TARGET_SCALE
    if dist < REACH_DIST:
        return "target_reached", "stop"
    if rays[2] < FRONT_CLEAR or rays[1] < SIDE_CLEAR or rays[3] < SIDE_CLEAR:
        left_space = rays[3] + rays[4]
        right_space = rays[0] + rays[1]
        return "obstacle_ahead", ("turn_left" if left_space >= right_space else "turn_right")
    if bearing > HEADING_TOL:
        return "target_off_heading", "turn_left"
    if bearing < -HEADING_TOL:
        return "target_off_heading", "turn_right"
    return "path_clear", "forward"


def expert_label(feat: np.ndarray) -> int:
    return ACTIONS.index(analyse(feat)[1])


def apply_action(arena: Arena, pos: np.ndarray, heading: float, action: str) -> tuple[np.ndarray, float, bool]:
    """Returns (new_pos, new_heading, collided)."""
    if action == "forward":
        new = pos + STEP_LEN * np.array([math.cos(heading), math.sin(heading)])
        if arena.is_free(new):
            return new, heading, False
        return pos, heading, True
    if action == "turn_left":
        return pos, wrap_angle(heading + TURN_RATE), False
    if action == "turn_right":
        return pos, wrap_angle(heading - TURN_RATE), False
    return pos, heading, False  # stop


SITUATIONS = ("approach", "cruise", "avoid", "orient")


@dataclass
class RobotWorldSpec:
    """How a robot's private world differs from the others (the source of non-IID data).

    `mix` = how often this robot finds itself in each situation:
      approach: target within reach            -> mostly 'stop'
      cruise  : heading roughly at a far target -> mostly 'forward'
      avoid   : close to and facing an obstacle -> mostly 'turn' away
      orient  : arbitrary heading, far target   -> mostly 'turn' toward target
    A docking robot rarely meets obstacles, a warehouse robot rarely docks, and so on.
    Alone, each robot never learns the situations it seldom sees; federation fills the gaps.
    """
    role: str
    n_obstacles: int
    mix: dict
    seed: int


DEFAULT_SPECS = [
    RobotWorldSpec("docking robot", 2, {"approach": 0.70, "cruise": 0.20, "avoid": 0.00, "orient": 0.10}, 101),
    RobotWorldSpec("corridor cruiser", 4, {"approach": 0.10, "cruise": 0.70, "avoid": 0.00, "orient": 0.20}, 202),
    RobotWorldSpec("warehouse picker", 14, {"approach": 0.00, "cruise": 0.10, "avoid": 0.70, "orient": 0.20}, 303),
    RobotWorldSpec("explorer", 8, {"approach": 0.00, "cruise": 0.10, "avoid": 0.20, "orient": 0.70}, 404),
    RobotWorldSpec("generalist", 6, {"approach": 0.25, "cruise": 0.25, "avoid": 0.25, "orient": 0.25}, 505),
]
UNIFORM_MIX = {k: 0.25 for k in SITUATIONS}


def spec_for(index: int) -> RobotWorldSpec:
    if index < len(DEFAULT_SPECS):
        return DEFAULT_SPECS[index]
    base = DEFAULT_SPECS[index % len(DEFAULT_SPECS)]
    return RobotWorldSpec(base.role, base.n_obstacles, base.mix, 1000 + index)


def _unit(a: float) -> np.ndarray:
    return np.array([math.cos(a), math.sin(a)])


def _bearing_to(pos: np.ndarray, target: np.ndarray) -> float:
    v = target - pos
    return math.atan2(v[1], v[0])


def sample_situation(arena: Arena, rng: np.random.Generator, situation: str
                     ) -> tuple[np.ndarray, float, np.ndarray]:
    """Return (pos, heading, target) for one situation type."""
    if situation == "approach":
        pos = arena.random_free_point(rng)
        target = np.clip(pos + rng.uniform(0.05, 0.55) * _unit(rng.uniform(-math.pi, math.pi)), 0.2, arena.size - 0.2)
        return pos, float(rng.uniform(-math.pi, math.pi)), target
    if situation == "cruise":
        for _ in range(200):
            pos, target = arena.random_free_point(rng), arena.random_free_point(rng)
            if np.hypot(*(target - pos)) > 1.5:
                return pos, wrap_angle(_bearing_to(pos, target) + rng.uniform(-0.25, 0.25)), target
    if situation == "avoid":
        for _ in range(200):
            if len(arena.obstacles) and rng.random() < 0.8:
                cx, cy, r = arena.obstacles[rng.integers(len(arena.obstacles))]
                phi = rng.uniform(-math.pi, math.pi)
                pos = np.array([cx, cy]) + (r + rng.uniform(0.2, 0.8)) * _unit(phi)
                heading = wrap_angle(phi + math.pi + rng.uniform(-0.6, 0.6))  # facing the obstacle
            else:  # a wall
                side = int(rng.integers(4))
                d = rng.uniform(0.25, 0.8)
                u = rng.uniform(0.5, arena.size - 0.5)
                pos, face = [(np.array([d, u]), math.pi), (np.array([arena.size - d, u]), 0.0),
                             (np.array([u, d]), -math.pi / 2), (np.array([u, arena.size - d]), math.pi / 2)][side]
                heading = wrap_angle(face + rng.uniform(-0.6, 0.6))
            if arena.is_free(pos):
                return pos, heading, arena.random_free_point(rng)
    # orient (and fallback)
    pos = arena.random_free_point(rng)
    for _ in range(200):
        target = arena.random_free_point(rng)
        if np.hypot(*(target - pos)) > 1.5:
            break
    return pos, float(rng.uniform(-math.pi, math.pi)), target


def sample_states(arena: Arena, rng: np.random.Generator, n: int, mix: dict
                  ) -> tuple[np.ndarray, np.ndarray]:
    """Random (state -> expert label) pairs from one arena, following the robot's situation mix."""
    keys = list(SITUATIONS)
    p = np.array([mix.get(k, 0.0) for k in keys], dtype=np.float64)
    p /= p.sum()
    X = np.zeros((n, NUM_FEATURES), dtype=np.float32)
    y = np.zeros(n, dtype=np.int64)
    for i in range(n):
        pos, heading, target = sample_situation(arena, rng, keys[rng.choice(len(keys), p=p)])
        X[i] = features(arena, pos, heading, target)
        y[i] = expert_label(X[i])
    return X, y


def make_test_set(n_per_arena: int = 400, seed: int = 9999) -> tuple[np.ndarray, np.ndarray]:
    """Held-out global test set: FRESH arenas of every density, every situation equally likely."""
    rng = np.random.default_rng(seed)
    Xs, ys = [], []
    for n_obs in (2, 4, 6, 8, 14):
        arena = Arena.generate(rng, n_obs)
        X, y = sample_states(arena, rng, n_per_arena, UNIFORM_MIX)
        Xs.append(X)
        ys.append(y)
    return np.concatenate(Xs), np.concatenate(ys)


@dataclass
class Pose:
    pos: np.ndarray
    heading: float
    target: np.ndarray
    collisions: int = 0
    targets_reached: int = 0
    trail: list = field(default_factory=list)
