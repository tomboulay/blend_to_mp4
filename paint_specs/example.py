"""
Example paint spec, written for one particular two-file figure (file 0 = figure, file 1 = base).
The measurements fit only that model: copy the structure and use your own model's coordinates.
Colors taken from the reference render: teal coat with pale front panel and lilac-grey trim,
grey-teal trousers, charcoal boots, teal-and-white fur hat, blond hair, glowing blue orb,
silver scimitar with a gold hilt, stone base with autumn leaves.

How a paint spec works
----------------------
PARTS maps a part name to a color ("#RRGGBB") or to {"color": ..., "glow": 0-1, "min_brightness": 0-1}.
label(P, N, src, mesh) returns one part name per face, where
  P   = face centers (F, 3) in the files' own coordinates (mm, Z up)
  N   = face normals (F, 3)
  src = which input file each face came from (0 = first file given, 1 = second, ...)
Later rules overwrite earlier ones, so go from broad (whole body) to specific (hands, orb).
Coordinates were read off gridded close-up renders of the model.
This figure faces -X: its right hand (sword) is at +Y, its left hand (orb) at -Y.
"""
import numpy as np

RIM = "#BDEBFF"   # outline glow

PARTS = {
    # base
    "base":        "#8F8B84",
    "base_edge":   "#6E6B68",
    "leaf_red":    "#D23A22",
    "leaf_orange": "#E9852A",
    "leaf_yellow": "#E2C53C",
    "leaf_green":  "#97C23E",
    # clothes
    "boot":        {"color": "#4A4752", "min_brightness": 0.34},
    "trousers":    "#97BCBF",
    "coat":        "#4AA3AF",
    "coat_panel":  "#9FD3D6",
    "trim":        "#ABA7BC",
    "belt":        "#8D8C9A",
    "sleeve":      "#57AEB8",
    "cuff":        "#8D8C9A",
    "collar":      "#7FC4CA",
    # head
    "skin":        "#E9B58E",
    "hair":        "#E7C35A",
    "hat_fur":     "#F2F1EC",
    "hat_top":     "#3E9AA7",
    # props
    "blade":       "#CDD0D8",
    "hilt":        "#E0AE3A",
    "grip":        "#C08C2C",
    "orb":         {"color": "#5CC6FF", "glow": 0.7},
}

LEAF_COLORS = ["leaf_red", "leaf_orange", "leaf_yellow", "leaf_green", "leaf_orange", "leaf_red"]


def _between(v, lo, hi):
    return (v >= lo) & (v < hi)


def _fit_sphere(pts, r_range=(1.2, 2.4), tol=0.04, tries=3000, seed=1):
    """Robust (RANSAC) sphere fit: finds the true sphere even when fingers cover part of it."""
    rng = np.random.default_rng(seed)
    sub = pts[rng.choice(len(pts), min(len(pts), 4000), replace=False)]
    best, best_n = None, -1
    for _ in range(tries):
        q = sub[rng.choice(len(sub), 4, replace=False)]
        A = np.c_[2 * q, np.ones(4)]
        try:
            sol = np.linalg.solve(A, (q ** 2).sum(1))
        except np.linalg.LinAlgError:
            continue
        c = sol[:3]
        r2 = sol[3] + (c ** 2).sum()
        if r2 <= 0:
            continue
        r = np.sqrt(r2)
        if not (r_range[0] <= r <= r_range[1]):
            continue
        n = int((np.abs(np.linalg.norm(sub - c, axis=1) - r) < tol).sum())
        if n > best_n:
            best, best_n = (c, r), n
    c, r = best
    for _ in range(3):   # least-squares polish on the inliers
        inl = pts[np.abs(np.linalg.norm(pts - c, axis=1) - r) < tol * 1.5]
        A = np.c_[2 * inl, np.ones(len(inl))]
        sol, *_ = np.linalg.lstsq(A, (inl ** 2).sum(1), rcond=None)
        c = sol[:3]
        r = float(np.sqrt(sol[3] + (c ** 2).sum()))
    return c, r


def _clusters_2d(xy, cell=0.35):
    """Group points into blobs (one per leaf) by flood-filling occupied grid cells."""
    ij = np.floor(xy / cell).astype(int)
    cells = {}
    for k, key in enumerate(map(tuple, ij)):
        cells.setdefault(key, []).append(k)
    lab = np.full(len(xy), -1)
    cid = 0
    for start in cells:
        if lab[cells[start][0]] >= 0:
            continue
        stack = [start]
        while stack:
            c = stack.pop()
            if c not in cells or lab[cells[c][0]] >= 0:
                continue
            lab[cells[c]] = cid
            stack += [(c[0] + dx, c[1] + dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
        cid += 1
    return lab


def label(P, N, src, mesh):
    x, y, z = P[:, 0], P[:, 1], P[:, 2]
    L = np.full(len(P), "coat", dtype=object)

    # ---------------- base (second file): stone disc, darker edge, autumn leaves
    b = src == 1
    L[b] = "base"
    up = b & (N[:, 2] > 0.9)
    top = float(np.percentile(z[up], 30)) if up.any() else 1.8
    L[b & (np.abs(N[:, 2]) < 0.6)] = "base_edge"
    leaf = b & (z > top + 0.12)
    if leaf.any():
        lab = _clusters_2d(P[leaf, :2])
        idx = np.flatnonzero(leaf)
        # colour each leaf by its own cluster (ordered by angle so neighbours differ)
        ang = {c: np.arctan2(*P[idx[lab == c], :2].mean(0)[::-1]) for c in np.unique(lab)}
        order = {c: i for i, c in enumerate(sorted(ang, key=ang.get))}
        L[idx] = [LEAF_COLORS[order[c] % len(LEAF_COLORS)] for c in lab]

    f = src == 0   # ---------------- figure (first file)
    r_head = np.hypot(x + 1.2, y)

    # legs and coat, by height
    L[f & (z < 5.0)] = "boot"
    L[f & _between(z, 5.0, 11.3)] = "trousers"
    L[f & _between(z, 11.3, 12.9)] = "trim"
    L[f & _between(z, 17.0, 18.6) & (np.abs(y) < 4.6)] = "belt"
    # pale front panel of the coat (faces pointing forward, i.e. -X, near the centre line)
    L[f & _between(z, 18.6, 27.4) & (np.abs(y) < 2.4) & (x < -0.8)] = "coat_panel"
    # sleeves
    L[f & (y < -4.2) & (z > 21.5)] = "sleeve"            # left arm (orb)
    L[f & (y > 4.0) & (z > 16.0) & (z < 28)] = "sleeve"  # right arm (sword)
    L[f & _between(z, 27.4, 28.6) & (r_head < 3.0)] = "collar"

    # head: hair everywhere on the head, then face, neck and hat
    head = f & (z > 28.3) & (r_head < 4.4)
    L[head] = "hair"
    L[head & (x < -2.3) & (np.abs(y) < 1.8) & (z < 32.4)] = "skin"           # face
    L[f & _between(z, 27.9, 29.4) & (x < -0.6) & (np.abs(y) < 1.6) & (r_head < 2.6)] = "skin"  # neck
    hat = f & (z >= 32.7) & (r_head < 4.8)
    L[hat & (z < 34.6)] = "hat_fur"
    L[hat & (z >= 34.6)] = "hat_top"

    # left hand with the orb (around x -9.5, y -7.8, z 29.7)
    hand_l = f & (x < -5.2) & (y < -5.0) & _between(z, 26.8, 32.0)
    L[hand_l] = "skin"
    L[f & _between(x, -6.1, -5.1) & (y < -5.0) & _between(z, 26.5, 31.0)] = "cuff"
    box = f & _between(x, -11.6, -7.4) & _between(y, -10.0, -5.6) & _between(z, 27.6, 31.8)
    if box.sum() > 50:
        c, r = _fit_sphere(P[box])
        d = np.linalg.norm(P - c, axis=1)
        L[f & (d < r + 0.06)] = "orb"

    # right hand with the scimitar (blade plane around y 7)
    sw = f & _between(y, 5.0, 10.0)
    L[sw & (x < -4.7) & _between(z, 11.5, 22.0)] = "blade"
    L[sw & _between(x, -4.7, -2.9) & _between(z, 11.6, 16.8)] = "hilt"
    L[sw & _between(x, -2.9, 0.9) & _between(z, 13.0, 17.4)] = "skin"
    L[f & _between(y, 4.4, 9.5) & _between(x, -1.8, 2.4) & _between(z, 17.4, 18.7)] = "cuff"
    L[sw & (x >= 0.9) & _between(z, 13.0, 15.9)] = "grip"
    return L
