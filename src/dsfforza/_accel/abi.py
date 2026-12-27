"""Native ABI version and ctypes aliases shared by signatures and wrappers."""

import ctypes

ABI_VERSION = 17

_C_VOID_P = ctypes.c_void_p
_C_I8 = ctypes.c_int8
_C_I16 = ctypes.c_int16
_C_I32 = ctypes.c_int32
_C_I64 = ctypes.c_int64
_C_FLT = ctypes.c_float
_C_DBL = ctypes.c_double
_C_U8_P = ctypes.POINTER(ctypes.c_uint8)
_C_I8_P = ctypes.POINTER(ctypes.c_int8)
_C_I16_P = ctypes.POINTER(ctypes.c_int16)
_C_I32_P = ctypes.POINTER(ctypes.c_int32)
_C_I64_P = ctypes.POINTER(ctypes.c_int64)
_C_FLT_P = ctypes.POINTER(ctypes.c_float)
_C_DBL_P = ctypes.POINTER(ctypes.c_double)
