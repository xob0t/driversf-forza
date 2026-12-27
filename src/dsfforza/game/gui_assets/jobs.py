"""Garage picture workers, process initialization and render scheduling."""

from __future__ import annotations

from pathlib import Path

from dsfforza.formats import xds

from .image import Image
from .lettering import PLATE_RENDER_H, TEXT_FOLD, _text_plate
from .picture import compose_picture, picture_dds, preview_rgba, render_car
from .sources import ForzaUI, logo_image
from .strings import _forza_car_id_map

_PICTURE: dict = {}  # a render process's backdrop and DDS template (_start_render_process)


def _start_render_process(backdrop=None, template: bytes | None = None) -> None:
    """A render process: Idle priority, one BLAS thread (one_blas_thread), the backdrop and template its
    pictures are made on."""
    from dsfforza.build import gentle

    gentle.set_idle()
    one_blas_thread()
    _PICTURE.update(backdrop=backdrop, template=template)


def one_blas_thread():
    """Limit numpy's BLAS to one thread in this process (threadpoolctl; returns the limiter,
    whose restore_original_limits() undoes it). Its default, a thread per logical CPU,
    made Image.resize's matrix products ten times slower at Idle priority or beside the
    render processes (the threads wait for each other's CPU time), for the same result."""
    import numpy  # noqa: F401  (threadpoolctl limits the libraries loaded so far)
    from threadpoolctl import threadpool_limits

    return threadpool_limits(limits=1, user_api="blas")


def finish_picture(image: Image, logo, plate, backdrop: Image, template: bytes | None, png: Path) -> bytes:
    """A car's garage picture from its render (or thumbnail), logo and nameplate: the DXT5
    picture for gui.sp, and its preview written to `png`."""
    picture = compose_picture(image, logo, plate, backdrop)
    dds = picture_dds(picture, template)
    png.parent.mkdir(parents=True, exist_ok=True)
    png.unlink(missing_ok=True)  # maybe a hard link to an earlier build's
    xds.write_png(png, picture.w, picture.h, preview_rgba(picture))
    return dds


def _plate_task(key: tuple):
    """In a render process: a nameplate (text_plate's key)."""
    return _text_plate(*key)


def _logo_task(isos: list[Path] | None, make: str):
    """In a render process: build()'s logos(make), from this process's own ForzaUI."""
    if "ui" not in _PICTURE:
        _PICTURE["ui"] = ForzaUI.of(isos)
    ui = _PICTURE["ui"]
    return logo_image(ui, make.title()) or logo_image(ui, make)


def picture_plate_keys(text: str) -> list[tuple]:
    """The text_plate keys nameplate(text) may draw: the text on one line and,
    for more than one word, the two lines it would split it into."""
    render_h = max(2 * 34, PLATE_RENDER_H)  # nameplate()'s default max_h
    lines = [text]
    words = text.split()
    if len(words) > 1:
        best = min(range(1, len(words)), key=lambda k: abs(len(" ".join(words[:k])) - len(" ".join(words[k:]))))
        lines += [" ".join(words[:best]), " ".join(words[best:])]
    return [(line.upper().translate(TEXT_FOLD), render_h, 0.22) for line in lines]


def _picture_task(archive: Path, spool_id: int, logo, plate, png: Path):
    """In a render process: render_car and finish_picture."""
    image = render_car(archive, spool_id)
    return finish_picture(image, logo, plate, _PICTURE["backdrop"], _PICTURE["template"], png)


_THREAD_RENDER_MAX = 16  # small batches use ThreadPoolExecutor (avoids ~0.8s ProcessPool startup on Windows)


def _picture_task_threaded(archive, spool_id: int, logo, plate, png: Path, backdrop: Image, template: bytes | None):
    """In a render thread: render_car and finish_picture using explicit backdrop/template."""
    image = render_car(archive, spool_id)
    return finish_picture(image, logo, plate, backdrop, template, png)


class _Renders:
    """The garage pictures of the cars build() renders (all, or with `thumbnails` those
    without an FH1 thumbnail; not the `cached` spool IDs) made in `jobs` workers: each
    renders the car and finishes the picture (finish_picture: the DDS returned, the
    preview written). submit() hands them every car at once, its logo and nameplate drawn
    here, so they render while build() draws the HUD's plates. Small batches (<= 16 cars)
    use a ThreadPoolExecutor backed by jobpool slots (ctypes/NumPy/BLAS/PIL release the GIL
    without ProcessPool spawn overhead); larger batches use ProcessPoolExecutor. With jobs 1
    (or a car not foreseen, e.g. an empty thumbnail) build() makes the picture itself."""

    def __init__(
        self,
        archive_of,
        cars: list[dict],
        ui: ForzaUI,
        jobs: int,
        thumbnails: bool = False,
        cached: set | frozenset = frozenset(),
        backdrop: Image | None = None,
        template: bytes | None = None,
    ):
        self.archive_of, self.futures, self.pool = archive_of, {}, None
        self.backdrop, self.template = backdrop, template
        self._threaded = False
        self._slots: list = []
        self.order = []  # the cars (manifest entries) that will need a render
        if jobs > 1:
            car_ids = _forza_car_id_map() if thumbnails else {}
            for car in cars:
                if car["spool_id"] in cached:
                    continue
                car_id = car_ids.get(car["media"].lower()) if thumbnails else None
                if not thumbnails or not car_id or f"thumbnails/thumbnail_{car_id}.xds" not in ui.names:
                    self.order.append(car)
        if len(self.order) > 1:
            from dsfforza.build import jobpool
            from dsfforza.build.port_batch import RENDER_RAM

            wanted = min(jobs, len(self.order))
            if len(self.order) <= _THREAD_RENDER_MAX:
                from concurrent.futures import ThreadPoolExecutor

                slots = jobpool.lease("garage pictures", wanted, RENDER_RAM)
                try:
                    self.pool = ThreadPoolExecutor(max_workers=max(1, len(slots)))
                except BaseException:
                    for slot in slots:
                        slot.release()
                    raise
                self._slots = slots
                self._threaded = True
            else:
                # Each process on a slot of the machine's job pool (src/dsfforza/build/jobpool.py).
                self.pool = jobpool.executor(
                    wanted,
                    "garage pictures",
                    RENDER_RAM,
                    initializer=_start_render_process,
                    initargs=(backdrop, template),
                )

    def prefetch(self, plate_keys, makes, isos) -> tuple[dict, dict]:
        """({text_plate key: plate}, {make: logo or None}) drawn in the render workers
        (text_plate and logos are the same wherever they run); empty without them."""
        if self.pool is None:
            return {}, {}
        plate_keys, makes = list(dict.fromkeys(plate_keys)), list(dict.fromkeys(makes))
        if self._threaded:
            plates = list(self.pool.map(_plate_task, plate_keys)) if plate_keys else []
            return dict(zip(plate_keys, plates, strict=True)), {}
        plates = list(self.pool.map(_plate_task, plate_keys, chunksize=8))
        logos = list(self.pool.map(_logo_task, [isos] * len(makes), makes))
        return dict(zip(plate_keys, plates, strict=True)), dict(zip(makes, logos, strict=True))

    def submit(self, parts, png) -> None:
        """Start every picture: `parts(car)` gives its (logo, nameplate), `png(car)` the
        preview's path."""
        if self.pool is None:
            return
        for car in self.order:
            logo, plate = parts(car)
            if self._threaded:
                self.futures[car["spool_id"]] = self.pool.submit(
                    _picture_task_threaded,
                    self.archive_of(car["spool_id"]),
                    car["spool_id"],
                    logo,
                    plate,
                    png(car),
                    self.backdrop,
                    self.template,
                )
            else:
                self.futures[car["spool_id"]] = self.pool.submit(
                    _picture_task, self.archive_of(car["spool_id"]), car["spool_id"], logo, plate, png(car)
                )

    def picture(self, sid: int) -> bytes | None:
        """The DDS of a submitted car's picture (its preview is written), or None."""
        future = self.futures.pop(sid, None)
        if future is None:
            return None
        return future.result()

    def __enter__(self) -> _Renders:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        pool = self.pool
        self.pool = None
        try:
            if pool is not None:
                pool.shutdown(cancel_futures=True)
        finally:
            slots = list(self._slots)
            self._slots.clear()
            for slot in slots:
                slot.release()
