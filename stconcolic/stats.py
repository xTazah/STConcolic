"""Small statistics helpers (no SciPy): exact two-sided Mann-Whitney U test and the
Vargha-Delaney A12 effect size, as recommended for comparing randomized test generators
(Arcuri & Briand, ICSE 2011)."""
from itertools import combinations


def a12(x, y):
    """Probability that a run of X yields a larger value than a run of Y (ties count 1/2).
    0.5 = no difference; >= 0.71 is conventionally a 'large' effect."""
    gt = sum(1 for a in x for b in y if a > b)
    eq = sum(1 for a in x for b in y if a == b)
    return (gt + 0.5 * eq) / (len(x) * len(y))


def _u(x, y):
    return sum(1.0 if a > b else 0.5 if a == b else 0.0 for a in x for b in y)


def mann_whitney(x, y):
    """Exact two-sided p-value via the permutation distribution of U (fine for n <= 10)."""
    x, y = list(x), list(y)
    allv = x + y
    n, m = len(x), len(y)
    u_obs = _u(x, y)
    centre = n * m / 2
    obs = abs(u_obs - centre)
    total = extreme = 0
    for idx in combinations(range(n + m), n):
        s = set(idx)
        xs = [allv[i] for i in idx]
        ys = [allv[i] for i in range(n + m) if i not in s]
        total += 1
        if abs(_u(xs, ys) - centre) >= obs - 1e-12:
            extreme += 1
    return extreme / total


def compare(x, y, alpha=0.05):
    """'win' / 'loss' / 'tie' for X vs Y with significance and effect size."""
    if list(x) == list(y) or (len(set(x)) == 1 and set(x) == set(y)):
        return "tie", 1.0, 0.5
    p = mann_whitney(x, y)
    a = a12(x, y)
    if p < alpha:
        return ("win" if a > 0.5 else "loss"), p, a
    return "tie", p, a


if __name__ == "__main__":
    assert a12([1, 2, 3], [1, 2, 3]) == 0.5
    assert mann_whitney([5, 6, 7, 8, 9], [0, 1, 2, 3, 4]) < 0.01
    print("ok")
