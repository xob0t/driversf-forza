"""Camera projection, barycentric coordinates and visible surface attributes."""

from __future__ import annotations

import math

import numpy as np

from dsfforza.game.car_render.model import Camera, Scene


def _basis_from_fwd(fwd: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(right, up) basis matching np.cross(fwd, [0, 1, 0]) / norm and np.cross(right, fwd)."""
    fx, fy, fz = float(fwd[0]), float(fwd[1]), float(fwd[2])
    rx0, rz0 = -fz, fx
    rn = math.sqrt(rx0 * rx0 + rz0 * rz0)
    rx, ry, rz = rx0 / rn, 0.0 / rn, rz0 / rn
    right = np.array([rx, ry, rz], dtype=np.float64)
    up = np.array([ry * fz - rz * fy, rz * fx - rx * fz, rx * fy - ry * fx], dtype=np.float64)
    return right, up


class _View:
    def __init__(self, scene: Scene, camera: Camera, width: int, height: int, box=None):
        """box: the (lo, hi) corners to frame instead of the scene's own (render_compare
        frames our car and Forza's alike)."""
        if box is None:
            lo, hi = scene.bounds()
        else:
            lo, hi = (np.asarray(c, np.float64) for c in box)
        self.centre = (lo + hi) / 2
        diff = hi - lo
        length = float(max(diff))
        self.width, self.height = width, height
        self.ground = float(lo[1])
        self.lo, self.hi = lo, hi
        if camera.eye is not None:
            self.eye = np.asarray(camera.eye, np.float64)
            self.fwd = np.asarray(camera.look, np.float64) / np.linalg.norm(camera.look)
            self.eye_dir = -self.fwd
            self.right, self.up = _basis_from_fwd(self.fwd)
            self.focal = width / 2 / math.tan(math.radians(camera.fov) / 2)
            return
        ya, pa = math.radians(camera.yaw), math.radians(camera.pitch)
        # DSF: +z forward, +y up, +x the car's left: the camera on the front right.
        cpa = math.cos(pa)
        self.eye_dir = np.array([-math.sin(ya) * cpa, math.sin(pa), math.cos(ya) * cpa], dtype=np.float64)
        dist = camera.distance * length
        self.eye = self.centre + self.eye_dir * dist
        self.fwd = -self.eye_dir
        self.right, self.up = _basis_from_fwd(self.fwd)
        # Field of view: the car's bounding sphere fills the frame's width.
        radius = float(np.linalg.norm(diff)) / 2
        self.focal = width / 2 / math.tan(math.asin(min(0.99, radius / dist)))

    def project(self, p: np.ndarray):
        d = p - self.eye
        z = (d[..., 0] * self.fwd[0] + d[..., 1] * self.fwd[1]) + d[..., 2] * self.fwd[2]
        xr = (d[..., 0] * self.right[0] + d[..., 1] * self.right[1]) + d[..., 2] * self.right[2]
        yu = (d[..., 0] * self.up[0] + d[..., 1] * self.up[1]) + d[..., 2] * self.up[2]
        x = self.width / 2 + self.focal * xr / z
        y = self.height / 2 - self.focal * yu / z
        return x, y, z

    def rays(self, k: np.ndarray) -> np.ndarray:
        """Unit view rays (eye to pixel centre) for pixel indices k."""
        px = (k % self.width + 0.5 - self.width / 2) / self.focal
        py = -(k // self.width + 0.5 - self.height / 2) / self.focal
        d = self.fwd[None] + px[:, None] * self.right[None] + py[:, None] * self.up[None]
        return d / np.linalg.norm(d, axis=1, keepdims=True)


def _barycentrics(view: _View, sx, sy, sw, k: np.ndarray, tri: np.ndarray) -> np.ndarray:
    """Perspective-correct barycentrics (n, 3) of pixels k on triangles tri."""
    px, py = (k % view.width) + 0.5, (k // view.width) + 0.5
    ax, ay, bx, by, cx, cy = sx[tri, 0], sy[tri, 0], sx[tri, 1], sy[tri, 1], sx[tri, 2], sy[tri, 2]
    a = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    l0 = ((bx - px) * (cy - py) - (by - py) * (cx - px)) / a
    l1 = ((cx - px) * (ay - py) - (cy - py) * (ax - px)) / a
    lam = np.stack((l0, l1, 1 - l0 - l1), axis=1) * sw[tri]
    lam /= np.maximum(lam.sum(axis=1, keepdims=True), 1e-12)
    return lam


def _surface(scene: Scene, view: _View, sx, sy, sw, k: np.ndarray, tri: np.ndarray):
    """Interpolated attributes at pixels k on triangles tri: (normal, uv, ao, view ray)."""
    from dsfforza import _accel

    fast = _accel.car_render_surface(
        sx,
        sy,
        sw,
        scene.nrm,
        scene.uv,
        scene.ao,
        k,
        tri,
        view.fwd,
        view.right,
        view.up,
        view.width,
        view.height,
        view.focal,
    )
    if fast is not None:
        return fast
    lam = _barycentrics(view, sx, sy, sw, k, tri)
    l0, l1, l2 = lam[:, 0:1], lam[:, 1:2], lam[:, 2:3]
    nt = scene.nrm[tri]
    n = (l0 * nt[:, 0] + l1 * nt[:, 1]) + l2 * nt[:, 2]
    n /= np.maximum(np.sqrt((n[:, 0] ** 2 + n[:, 1] ** 2) + n[:, 2] ** 2)[:, None], 1e-9)
    ut = scene.uv[tri]
    uv = (l0 * ut[:, 0] + l1 * ut[:, 1]) + l2 * ut[:, 2]
    at = scene.ao[tri]
    ao = (lam[:, 0] * at[:, 0] + lam[:, 1] * at[:, 1]) + lam[:, 2] * at[:, 2]
    ray = view.rays(k)
    # Double-sided: the normal faces the camera.
    flip = ((n[:, 0] * ray[:, 0] + n[:, 1] * ray[:, 1]) + n[:, 2] * ray[:, 2]) > 0
    n[flip] *= -1
    return n, uv, ao, ray
