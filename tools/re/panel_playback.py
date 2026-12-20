"""Build the disposable panel playback fixture described in research/panel-playback.md.

uv run python tools/re/panel_playback.py
"""

from dataclasses import replace

from dsfforza import REPO
from dsfforza.build import gentle, jobpool
from dsfforza.formats import chnk, panel_animation, upvh


def pulse(track: panel_animation.Track) -> panel_animation.Track:
    """CTR3: hold the stock deployed pose through the idle shot, then stow
    while still at speed. The 6 s dwell is for the VM camera schedule only.
    """
    closed, raised = track.translation
    hold = replace(raised, time=raised.time + 6)
    stow = replace(closed, time=hold.time + raised.time)
    return replace(track, translation=(closed, raised, hold, stow))


def main() -> None:
    gentle.set_priority(gentle.IDLE)
    destination = REPO / "out/panel-playback.sp"
    with (
        jobpool.acquire("panel playback fixture", ram=384 << 20),
        (REPO / "out/vanilla/Install/dngvehicles.sp").open("rb") as f,
    ):
        root = chnk.read_chunk(f, 0)

        def hierarchy(spool_id):
            car = upvh.entries_for(f, root.entries, spool_id, None)[0]
            return chnk.child(chnk.child(car, "NONR"), "UPVH")

        ctr = hierarchy(240)
        raw = chnk.leaf_bytes(f, ctr)
        stock = panel_animation.read(raw)
        (track,) = stock.tracks
        ctr.payload = panel_animation.write(raw, replace(stock, tracks=(pulse(track),)))

        # The same speed track on a fixed, hinge-less child. A record range
        # alone should do nothing, despite a valid transform slot.
        fixed = hierarchy(243)
        raw = chnk.leaf_bytes(f, fixed)
        (spoiler,) = [r for r in upvh.parse(raw).records if r.role == 124]
        assert spoiler.hinge == -1
        fixed.payload = panel_animation.write(raw, panel_animation.Animation((track,), {spoiler.index: range(1)}))

        # Isolate the trigger on a visible rear panel. Leave its poses untouched.
        vent = hierarchy(242)
        raw = chnk.leaf_bytes(f, vent)
        original = panel_animation.read(raw)
        (wing,) = original.tracks
        vent.payload = panel_animation.write(raw, replace(original, tracks=(replace(wing, kind=3),)))

        with destination.open("wb") as out:
            chnk.write_chunk(out, f, root.entries, root.version)
    print(destination)


if __name__ == "__main__":
    main()
