"""The stock importer keeps its original entry points after loading all submodules."""

from dsfforza.build import fh4 as build
from dsfforza.convert import fh4
from dsfforza.convert.fh4 import clips, export, lids, parts, scene, selection, sheets


def test_importer_entry_points():
    assert build.read_car is fh4.read_car is export.read_car
    assert fh4.reader is scene.reader
    assert fh4.stock is scene.stock
    assert fh4.palette is scene.palette
    assert fh4.models is parts.models
    assert fh4.gauges is clips.gauges
    assert fh4.motion is clips.motion
    assert fh4.shift_pattern_path is selection.shift_pattern_path


def test_importer_class_identity():
    assert fh4.Spec is scene.Spec
    assert fh4.Library is scene.Library
    assert fh4.Sheets is sheets.Sheets
    assert fh4.ClipData is clips.ClipData
    assert fh4.LidSection is lids.LidSection
