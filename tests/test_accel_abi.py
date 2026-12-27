"""ABI 17 registration order and types from _accel.py at 1feb0fa4 (before the split)."""

import ctypes
from unittest import mock

from dsfforza import _accel


def test_abi_17_signatures():
    # Spell out fixed-width types independently of the aliases in abi.py.
    i32, i64 = ctypes.c_int32, ctypes.c_int64
    f32, f64 = ctypes.c_float, ctypes.c_double
    u8, ptr = ctypes.c_uint8, ctypes.c_void_p
    argtypes = {
        "i32": i32,
        "i64": i64,
        "f32": f32,
        "f64": f64,
        "u8": u8,
        "ptr": ptr,
        "pi8": ctypes.POINTER(ctypes.c_int8),
        "pi16": ctypes.POINTER(ctypes.c_int16),
        "pi32": ctypes.POINTER(i32),
        "pi64": ctypes.POINTER(i64),
        "pf32": ctypes.POINTER(f32),
        "pf64": ctypes.POINTER(f64),
        "pu8": ctypes.POINTER(u8),
        "pptr": ctypes.POINTER(ptr),
        "ppf64": ctypes.POINTER(ctypes.POINTER(f64)),
    }
    signatures = [
        ("dsff_accel_abi_version", "", i32),
        ("dsff_accel_free", "ptr", None),
        ("dsff_visibility_raster", "pf64 pi64 i64 i32 pf64 pi64 pu8 pu8", None),
        ("dsff_visible_triangles_eye", "pf64 pf64 pf64 pu8 i64 i32 f64 f64 pu8", i32),
        ("dsff_triangles_cells", "i64 i64 pf64 i64 pi64 pptr pptr", i64),
        ("dsff_texels_many", "pf64 i64 pi64 pptr pptr pptr", i64),
        ("dsff_lenses_intersect", "pf64 pf64 i64 pf64 pf64 pf64 pf64 pf64 i64 f64 f64 pptr pptr pptr pptr pptr", i64),
        ("dsff_lenses_closing", "pf64 pf64 i64 f64 pf64", i32),
        ("dsff_dds_colour_blocks", "pu8 i64 pu8", None),
        ("dsff_dds_alpha_blocks", "pu8 i64 pu8", None),
        ("dsff_dds_encode_dxt1", "pu8 i32 i32 pu8", None),
        ("dsff_dds_encode_dxt5", "pu8 i32 i32 pu8", None),
        ("dsff_dds_decode_rgba", "pu8 i32 i32 i32 pu8", None),
        ("dsff_dds_downsample_rgba", "pu8 i32 i32 pu8", i32),
        ("dsff_xds_untile", "pu8 i64 i32 i32 i32 pu8", i32),
        ("dsff_wheel_turn", "pf64 i64 pf64 pf64 i64 pf64", i32),
        ("dsff_wheel_rays", "pf64 pf64 i64 pf64 i64 pf64 i32 f64 i32 i32 f64 pf64", i32),
        ("dsff_wheel_face_raster", "pf64 i64 f64 f64 pf64 i32 pf64 pf64 i32 f64 pi64 pf64", i32),
        ("dsff_body_sky", "pf64 pf64 i64 pf64 i64 pf64 i32 f64 pf64", i32),
        ("dsff_body_sky_bvh_create", "pf64 i64", ptr),
        ("dsff_body_sky_bvh_destroy", "ptr", None),
        ("dsff_body_sky_bvh_query", "ptr pf64 pf64 i64 pf64 i32 f64 pf64", i32),
        ("dsff_ray_hits_bvh", "ptr pf64 pf64 i64 f64 pf64 i32 i32 i32 pu8", i32),
        ("dsff_dash_curves_raster", "pf32 i32 i32 pf64 pf64 i64", None),
        ("dsff_dash_curves_raster_signed", "pf32 i32 i32 pf64 pf64 i64 i32", None),
        ("dsff_dash_mesh_dedup", "pi64 i64 pf64 pf64 pf64 i32 i32 i32 i32 i32 pptr pptr pptr pptr", i64),
        ("dsff_dash_sample_bilinear_f64", "pf32 i32 i32 i32 pf64 pf64 i64 pf64", None),
        ("dsff_dash_sample_bilinear_f32", "pf32 i32 i32 i32 pf32 pf32 i64 pf64", None),
        ("dsff_dash_blend", "pf32 pf32 i64 pf32 i64 pf32 i64 i32 i32 i32", None),
        ("dsff_dash_blur", "pf32 i32 i32 pf32 i32 i32 i32 i32 i32 pf32", i32),
        ("dsff_dash_tex_sample_sep", "pf32 i32 i32 i32 pf32 i32 pf32 i32 pf32", i32),
        ("dsff_dash_blend_sparse", "pf32 pf32 i64 i64 i32 i32 pi32 pi32 pf32 pf32 i64 i32 i32", None),
        ("dsff_plates_depth_map", "pf64 pi8 pi8 i64 f64 f64 f64 i32 i32 pf64 pi8 pi8 pi32 pu8", None),
        ("dsff_sound_sweep_loop", "pf64 i64 pf64 i32 pf64 pf64 pf64 pf64 i64 pf64", i32),
        ("dsff_ima_encode_blocks", "pi32 pi32 i64 pi32 pi64 pf64", None),
        ("dsff_ima_decode_blocks", "pu8 i64 pi64", None),
        ("dsff_ima_lookahead_blocks", "pi32 pu8 i64 pi64 i64", i32),
        (
            "dsff_wheel_side_depth_scatter",
            "pf64 i64 pf64 i64 i32 pu8 pf64 i32 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64",
            i64,
        ),
        ("dsff_triangles_texels", "pu8 i64 i64 i64 pf64 i64 pi64 pptr", i64),
        ("dsff_single_link", "pf64 i64 f64 pi32", i32),
        ("dsff_plates_rest", "pf64 pf64 pf64 i64 pf64 pf64 i32 pf64 i32 f64 pi32 pi32 pf64 pf64", i32),
        ("dsff_cutout_tri", "pu8 i32 i32 pf64 f64 f64 i32 f64 pi32 pi32 pi32 pptr", i64),
        ("dsff_glass_filled_and_rim", "pi32 pi32 i64 f64 f64 f64 pi32 pi32 pptr pptr", i64),
        (
            "dsff_glass_pane_past_batch",
            "pf64 i64 i32 i32 pi32 pi32 pi32 pi32 pi32 pi32 i64 pu8 i32 i32 f64 f64 f64 pf64 i64 pf64",
            i32,
        ),
        (
            "dsff_glass_pane_lift_batch",
            "pf64 pf64 pf64 i64 pf64 i32 i32 pi32 pi32 pi32 pi32 pi32 pi32 i64 f64 f64 f64 f64 pf64 i64 pu8 pf64 pf64",
            i32,
        ),
        ("dsff_glass_fin_heights", "pf64 i64 pf64 f64 pf64", i32),
        ("dsff_trim_fill_views", "pf64 i64 f64 f64 i32 pf64 i32 pi32 pf64 pf64 pf64 pi32 pi32 ppf64", None),
        ("dsff_trim_classify_batch", "pi16 i32 pi64 i64 i32 f64 f64 f64 f64 f64 i32 f64 f64 f64 pf64 pi8", i32),
        ("dsff_car_render_fragments", "pf64 pf64 pf64 i64 i32 i32 pptr pptr pptr", i64),
        ("dsff_car_render_fragments_v2", "pf64 pf64 pf64 i64 i32 i32 i32 pptr pptr pptr", i64),
        ("dsff_car_render_opaque", "pf64 pf64 pf64 pi64 i64 pu8 i32 i32 f64 pf32 pi64 pf32 pf32 pu8 f64 f64 f64", None),
        (
            "dsff_car_render_opaque_alpha",
            "pf64 pf64 pf64 pi64 i64 pu8 i32 i32 f64 pf32 pi64 pf32 pf32 pu8 f64 f64 f64 pf32 pi32 pi64 pi32 pi32 i32 pu8",
            None,
        ),
        ("dsff_car_render_coverage", "pf32 i64 pf64 pf64 pf64 pf64 i32 i32 f64 pu8", i32),
        ("dsff_cov_iou_grid", "pu8 i32 i32 pu8 pu8 i32 i32 i64 pi32 pi32 pi32 i64 pf64", i32),
        ("dsff_zbuffer_fragments", "pf64 pf64 i64 f64 f64 i32 i32 i32 f64 f64 pptr pptr pptr pptr", i64),
        ("dsff_dash_quad_blend_sep", "pf32 pf32 i64 pf32 i32 i32 pf32 i32 pf32 i32 f32 f32 f32 f32 pi32 pi32", i32),
        (
            "dsff_dash_shade_mesh",
            "pi32 pi32 pf64 pf64 i64 i32 i32 pf32 i32 i32 i32 f64 f64 f64 f64 f32 f32 f32 f32 pptr pptr pptr pptr",
            i64,
        ),
        ("dsff_dash_rgb_to_u8", "pf32 i64 pu8 i64 i32 i32", None),
        ("dsff_dash_write_image_ss2", "pf32 i64 pu8 i64 i32 i32", None),
        ("dsff_dash_rpm_diff", "i32 i64 i32 u8 f32 pu8 pu8 pu8 pu8 pi32 pf32 pi32 pu8 pu8", i32),
        ("dsff_car_render_project", "pf32 pf32 i64 pf64 pf64 pf64 pf64 i32 i32 f64 pf64 pf64 pf64 pu8 pu8", None),
        (
            "dsff_car_render_surface",
            "pf64 pf64 pf64 pf32 pf32 pf32 pi64 pi64 i64 pf64 pf64 pf64 i32 i32 f64 pf64 pf64 pf64 pf64",
            None,
        ),
        ("dsff_car_render_shadow", "pi64 i64 pf64 pf64 pf64 pf64 i32 i32 f64 f64 f64 f64 f64 f64 f64 f64 pf64", None),
        (
            "dsff_grid_nearest",
            "pf64 i64 f64 f64 i64 i64 i64 i64 i64 i64 pi64 pi64 pi64 pi64 i64 pi64 pf64 i64 i32 pf64 pi64 pi64 pu8",
            i32,
        ),
        ("dsff_grid_create", "pf64 i64 f64 i64 i64 i64 i64 i64 i64 pi64 pi64 pi64 pi64 i64 pi64", ptr),
        ("dsff_grid_nearest_handle", "ptr pf64 i64 i32 f64 pf64 pi64 pi64 pu8", i32),
        ("dsff_grid_destroy", "ptr", None),
        ("dsff_refine_box", "pu8 i32 i32 pu8 pu8 i32 i32 i64 i32 i32 i32 i32 i32 i32 pi32 pi32 pi32 pf64", i32),
        ("dsff_body_sky_bvh_query_mt", "ptr pf64 pf64 i64 pf64 i32 f64 i32 pf64", i32),
        ("dsff_body_sky_mt", "pf64 pf64 i64 pf64 i64 pf64 i32 f64 i32 pf64", i32),
        (
            "dsff_dash_quad_layer_box",
            "i32 i32 i32 i32 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f32 f32 f32 f32 pf32 i32 i32 i32 f64 f64 f64 f64 pi32 pi32 pi32 pi32 pi32 pptr pptr",
            i32,
        ),
        ("dsff_dash_tjunction_hits", "pf64 i64 pf64 pf64 pi32 pf64 pf64 pi32 i64 pi64 pptr pptr", i64),
        (
            "dsff_uv1_lookup_handle",
            "ptr pi64 pf64 pf64 pf64 pf64 i64 pf64 pu8 pf64 i64 i32 f64 f64 pf64 pf64 pi64 pu8",
            i32,
        ),
        ("dsff_damage_votes_create", "pf64 pf64 pf64 pi64 pi64 pi32 pi32 i64", ptr),
        ("dsff_damage_votes_query", "ptr pf64 pu8 pf64 i64 f64 f64 i32 f64 pi32 pu8", i32),
        ("dsff_damage_votes_destroy", "ptr", None),
        ("dsff_exposed_smooth_labels", "pi32 pf64 pi64 i64 i32 f64 i32 f64 pi32", i32),
        ("dsff_encode_vertices", "i32 pf64 pf64 pf64 pf64 pu8 pf64 i64 f64 pu8", i32),
        ("dsff_plate_coverage", "pf64 i32 i32 i32 i32 f64 f64 f64 pi64 pi64 pi32 i32 pi32", i32),
        ("dsff_exposed_ray_visibility", "pf64 i64 pf64 pi8 i64 pf64 i32 i32 f64 f64 pf64 pf64", i32),
        ("dsff_uv1_lookup", "pf64 pf64 pf64 pf64 i64 pf64 pu8 pf64 pi64 pi64 i64 f64 pf64 pf64 pi64 pu8", i32),
        ("dsff_damage_votes", "pf64 pf64 pf64 pi64 pi64 pi32 pi32 i64 pf64 pu8 pf64 i64 f64 f64 i32 f64 pi32 pu8", i32),
        ("dsff_border_motion", "pf64 pi32 i64 f64 pi32", i32),
        ("dsff_lzx_decompress", "pu8 i64 pu8 i64 i32 pi64", i32),
        ("dsff_harmonic_fill", "pf64 pu8 i32 i32 i32 f64 f64", i32),
        ("dsff_backdrop_median", "pu8 pu8 i32 i32 i32 i32 i32 i32 i32 i32 pu8 pu8", i32),
        ("dsff_match_glyph", "pu8 i32 i32 pu8 i32 i32 i32 i32 i32 i32 pf64 pi32 pi32", i32),
        ("dsff_emblem_cluster_3d", "pf64 i64 f64 pi32", i32),
        ("dsff_emblem_rasterize", "pf64 pf64 pf64 pf64 pf64 pu8 i64 pf64 pu8 i32 i32 i32 i32 i32 pu8 pf32", i32),
        (
            "dsff_car_render_shade_studio",
            "pf64 pf64 pf32 pf64 pf64 i64 pf64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 f64 i32 i32 pf32 i32 pf32 pf32 f64 f64 pu8 i32 i32 pf32 pf32 pf32 pf32",
            i32,
        ),
        ("dsff_paint_solve", "pf64 f64 f64 i32 pf64 pf64 i32 pf64", i32),
        ("dsff_dash_edram_to_srgb_u8", "pf32 i64 i32 i64 pu8 i32 pu8 i64", i32),
        ("dsff_dash_downsample_2x2", "pf32 i64 i32 i32 i32 pf32", i32),
        ("dsff_gr2_deltas", "i32 pi32 pu8 pf64 pi32 pi32 pf64 pf64 pf64 pf64 i32 pi32 pf64 f64 pf64", i32),
        (
            "dsff_atlas_render_block",
            "pu8 i32 i32 i32 i32 i32 i32 i32 f64 i32 i32 f64 i32 f64 f64 pu8 pu8 i32 pu8 pu8 i32 pu8",
            i32,
        ),
        ("dsff_dds_encode_mips", "pu8 i32 i32 i32 i32 i32 pu8", i32),
        ("dsff_dedup_pos_nrm", "pf64 pf64 i64 pi64 pi64", i64),
        ("dsff_body_sky_bvh_query_union", "ptr ptr pf64 pf64 i64 pf64 i32 f64 pf64", i32),
        ("dsff_ray_hits_bvh_transformed", "ptr pf64 pf64 i64 f64 pf64 i32 i32 i32 f64 f64 f64 f64 pu8", i32),
        ("dsff_carbin_decode_pool", "pu8 i64 i32 pf64 pf64 pf64 pf64 pf64 pf64 pf64 pu8 pu8 pi16 pf64", i32),
        ("dsff_carbin_decode_indices", "pu8 i64 i32 i32 pi32", i64),
        ("dsff_oodle1_decompress", "pu8 i64 i64 i64 i64 pu8", i32),
        ("dsff_damage_normal_deltas", "pu8 i64 i32 i32 pi32 i64 pi64 pf64 pf64 i64 i32", i32),
        ("dsff_pin_weights", "pf64 i64 pf64 i64 f64 pf64", i32),
        (
            "dsff_exposed_zone_votes",
            "pf64 i64 i32 pi32 pi32 pi32 pf64 pf64 pu8 pf64 pi64 pi64 pi64 pf64 f64 f64 f64 pi32",
            i32,
        ),
        ("dsff_remap_indices_i32", "pi32 i64 pi32 i64 i32 i32 pi32 pi32 pi32", i64),
        ("dsff_image_resize", "pu8 i32 i32 i32 i32 pu8", i32),
        ("dsff_fit_vanilla_silhouette", "pf32 i64 pf64 pf64 pu8 pu8 i32 i32 i32 i32 i32 pf64 pu8", i32),
        ("dsff_car_render_to_rgba", "pf32 pf32 pi64 i64 i64 f32 f32 f32 f32 f32 i32 pu8", i32),
        ("dsff_glass_pieces", "pf64 i64 f64 pi32 pi32", i32),
        (
            "dsff_glass_bin_pane",
            "pf64 i64 f64 f64 f64 pi32 pi32 pptr pptr pptr pi64 pptr pi64 pptr pptr pptr pi64 pptr pi64",
            i32,
        ),
        ("dsff_glass_window_rim", "pf64 i64 pf64 pf64 f64 i32 pi32 pf64 pf64 pf64", i32),
        ("dsff_glass_donor_pieces", "pf64 i64 pf64 pf64 f64 pptr", i64),
        ("dsff_remap_sub_local", "ptr i64 i64 ptr ptr i32 i32 ptr ptr ptr ptr", i64),
        ("dsff_remap_sub_multi", "pptr i32 i64 pi32 pi32 i64 i32 i32 pi32 pi32 pi32 pi32", i64),
        (
            "dsff_encode_sub_vertices",
            "i32 ptr ptr ptr ptr ptr ptr i64 ptr ptr i64 i32 f64 f64 f64 f64 f64 f64 f64 i32 f64 f64 f64 f64 f64 f64 ptr i64 i32 ptr ptr ptr i32 ptr f64 f64 f64 f64 f64 ptr",
            i32,
        ),
        ("dsff_tyre_uvs", "pf64 i64 f64 f64 f64 f64 pf64 i32 pf64 i32 pf64 pf64 pf64 pi64", i32),
        ("dsff_ima_encode_many", "pi32 i64 pi64 i64 i32 pu8", i32),
        ("dsff_wheel_paint_scale_apply", "pu8 i32 i32 pi16 pu8 i32", i32),
    ]
    expected = [(name, [argtypes[t] for t in args.split()], result) for name, args, result in signatures]
    assert _accel.ABI_VERSION == 17
    assert len(_accel._SIGNATURES) == 119
    assert [(name, args, result) for name, (args, result) in _accel._SIGNATURES.items()] == expected


def test_load_hook_applies_to_regular_and_track4_kernels():
    with mock.patch("dsfforza._accel.load", return_value=None) as load:
        assert _accel.body_sky_bvh_create(None) is None
        load.assert_called_once_with()
    with mock.patch.object(_accel, "load", return_value=None) as load:
        assert _accel.image_resize(None, 1, 1) is None
        load.assert_called_once_with()


def test_accel_tracebacks_keep_module_cause():
    from dsfforza.build import port_batch

    for path in ("_accel/geometry.py", "_accel/damage.py", r"_accel\runtime.py"):
        text = f'File "src/dsfforza/{path}", line 12\nValueError: x'
        assert port_batch.cause_of(text) == "_accel.py: ValueError"
        assert port_batch.fallback_for({"traceback": text}, ["--damage"]) is None
