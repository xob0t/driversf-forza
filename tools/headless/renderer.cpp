// DSFFGPU1. The stream supplies the shaders and all car-specific data.
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d9.h>
#include <wrl/client.h>

#include <algorithm>
#include <bit>
#include <climits>
#include <cstdio>
#include <cstring>
#include <format>
#include <fstream>
#include <stdexcept>
#include <vector>

using Microsoft::WRL::ComPtr;
using Texture = ComPtr<IDirect3DBaseTexture9>;
using Surface = ComPtr<IDirect3DSurface9>;
using Device = IDirect3DDevice9*;

static void require(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

static void check(HRESULT result, const char* call) {
    if (FAILED(result))
        throw std::runtime_error(std::format("{} failed (HRESULT {:#010x})", call, DWORD(result)));
}
#define CHECK(call) check((call), #call)

struct Input {
    std::ifstream file;
    std::streamoff left;

    explicit Input(const wchar_t* path) : file(path, std::ios::binary | std::ios::ate), left(file.tellg()) {
        require(left >= 0 && file.seekg(0), "cannot open input");
        char magic[8];
        read(magic, sizeof magic);
        require(!memcmp(magic, "DSFFGPU1", sizeof magic), "expected DSFFGPU1");
    }

    void read(void* dest, size_t bytes) {
        require(bytes <= size_t(left) && file.read(static_cast<char*>(dest), bytes), "truncated input");
        left -= bytes;
    }

    UINT u32() {
        UINT n;
        read(&n, sizeof n);
        return n;
    }

    template<class T>
    std::vector<T> blob() {
        UINT bytes = u32();
        require(bytes && bytes % sizeof(T) == 0 && bytes <= left, "invalid blob length");
        std::vector<T> result(bytes / sizeof(T));
        read(result.data(), bytes);
        return result;
    }
};

struct Window {
    HWND handle = CreateWindowExW(WS_EX_NOACTIVATE, L"STATIC", L"", WS_POPUP,
                                  0, 0, 1, 1, nullptr, nullptr, GetModuleHandleW(nullptr), nullptr);
    ~Window() { if (handle) DestroyWindow(handle); }
};

static ComPtr<IDirect3DDevice9> createDevice(HWND window, D3DCAPS9& caps) {
    require(window != nullptr, "cannot create hidden window");
    ComPtr<IDirect3D9> api;
    api.Attach(Direct3DCreate9(D3D_SDK_VERSION));
    require(api != nullptr, "Direct3DCreate9 failed");
    // Creating an FP16 surface alone does not guarantee alpha blending or
    // alpha test support. Vehicle glass and decals need both.
    D3DDISPLAYMODE mode{};
    CHECK(api->GetAdapterDisplayMode(D3DADAPTER_DEFAULT, &mode));
    CHECK(api->CheckDeviceFormat(D3DADAPTER_DEFAULT, D3DDEVTYPE_HAL, mode.Format,
          D3DUSAGE_RENDERTARGET | D3DUSAGE_QUERY_POSTPIXELSHADER_BLENDING,
          D3DRTYPE_SURFACE, D3DFMT_A16B16G16R16F));
    for (auto fmt : {D3DFMT_A16B16G16R16F, D3DFMT_A8R8G8B8})
        CHECK(api->CheckDepthStencilMatch(D3DADAPTER_DEFAULT, D3DDEVTYPE_HAL, mode.Format, fmt, D3DFMT_D24S8));
    D3DPRESENT_PARAMETERS pp{};
    pp.hDeviceWindow = window;
    pp.Windowed = TRUE;
    pp.SwapEffect = D3DSWAPEFFECT_DISCARD;
    pp.BackBufferWidth = pp.BackBufferHeight = 1;
    ComPtr<IDirect3DDevice9> device;
    CHECK(api->CreateDevice(D3DADAPTER_DEFAULT, D3DDEVTYPE_HAL, window,
                            D3DCREATE_HARDWARE_VERTEXPROCESSING, &pp, &device));
    CHECK(device->GetDeviceCaps(&caps));
    require(caps.VertexShaderVersion >= D3DVS_VERSION(3, 0) &&
            caps.PixelShaderVersion >= D3DPS_VERSION(3, 0), "Shader Model 3 required");
    return device;
}

static void dimensions(UINT w, UINT h, const D3DCAPS9& caps) {
    require(w && h && w <= caps.MaxTextureWidth && h <= caps.MaxTextureHeight,
            "invalid dimensions or larger than device caps");
}

// D3DFORMAT byte sizes. A DXT row consists of complete 4x4 blocks even at 1x1.
struct Layout { UINT bytes, rows; };

static Layout layout(D3DFORMAT fmt, UINT w, UINT h) {
    switch (fmt) {
    case D3DFMT_DXT1: case D3DFMT_DXT2: case D3DFMT_DXT3: case D3DFMT_DXT4: case D3DFMT_DXT5:
        return {((w + 3) / 4) * (fmt == D3DFMT_DXT1 ? 8u : 16u), (h + 3) / 4};
    case D3DFMT_L8: case D3DFMT_A8: case D3DFMT_A4L4: case D3DFMT_R3G3B2:
        return {w, h};
    case D3DFMT_R16F: case D3DFMT_L16: case D3DFMT_A8L8: case D3DFMT_V8U8:
    case D3DFMT_R5G6B5: case D3DFMT_X1R5G5B5: case D3DFMT_A1R5G5B5:
    case D3DFMT_A4R4G4B4: case D3DFMT_X4R4G4B4: case D3DFMT_A8R3G3B2:
    case D3DFMT_L6V5U5: case D3DFMT_CxV8U8:
        return {2 * w, h};
    case D3DFMT_R8G8B8:
        return {3 * w, h};
    case D3DFMT_R32F: case D3DFMT_G16R16F: case D3DFMT_G16R16: case D3DFMT_V16U16:
    case D3DFMT_A8R8G8B8: case D3DFMT_X8R8G8B8: case D3DFMT_A8B8G8R8: case D3DFMT_X8B8G8R8:
    case D3DFMT_A2R10G10B10: case D3DFMT_A2B10G10R10: case D3DFMT_A2W10V10U10:
    case D3DFMT_Q8W8V8U8: case D3DFMT_X8L8V8U8:
        return {4 * w, h};
    case D3DFMT_A16B16G16R16F: case D3DFMT_G32R32F: case D3DFMT_A16B16G16R16: case D3DFMT_Q16W16V16U16:
        return {8 * w, h};
    case D3DFMT_A32B32G32R32F:
        return {16 * w, h};
    default:
        throw std::runtime_error(std::format("unsupported texture format {:#x}", UINT(fmt)));
    }
}

static Texture texture(Input& in, Device dev, const D3DCAPS9& caps) {
    UINT w = in.u32(), h = in.u32();
    auto fmt = D3DFORMAT(in.u32());
    UINT flags = in.u32();
    bool cube = (flags & 0x80000000u) != 0;
    UINT levels = flags & 0x7fffffffu;
    dimensions(w, h, caps);
    require(!cube || w == h, "cube faces must be square");
    require(levels && levels <= UINT(std::bit_width(std::max(w, h))), "invalid mip count");
    ComPtr<IDirect3DTexture9> flat;
    ComPtr<IDirect3DCubeTexture9> box;
    for (UINT f = 0; f < (cube ? 6u : 1u); ++f) {
        auto face = D3DCUBEMAP_FACES(f);
        for (UINT mip = 0; mip < levels; ++mip) {
            auto [bytes, rows] = layout(fmt, std::max(1u, w >> mip), std::max(1u, h >> mip));
            UINT size = in.u32();
            require(size == size_t(bytes) * rows && size <= in.left, "invalid mip size");
            D3DLOCKED_RECT lock;
            if (cube) {
                if (!box) CHECK(dev->CreateCubeTexture(w, levels, 0, fmt, D3DPOOL_MANAGED, &box, nullptr));
                CHECK(box->LockRect(face, mip, &lock, nullptr, 0));
            } else {
                if (!flat) CHECK(dev->CreateTexture(w, h, levels, 0, fmt, D3DPOOL_MANAGED, &flat, nullptr));
                CHECK(flat->LockRect(mip, &lock, nullptr, 0));
            }
            require(lock.Pitch >= int(bytes), "short mip pitch");
            for (UINT y = 0; y < rows; ++y)
                in.read(static_cast<BYTE*>(lock.pBits) + size_t(y) * lock.Pitch, bytes);
            if (cube) CHECK(box->UnlockRect(face, mip));
            else CHECK(flat->UnlockRect(mip));
        }
    }
    return cube ? Texture(box) : Texture(flat);
}

// Create*Shader and CreateVertexDeclaration take uncounted pointers. Walk the
// SM3 token lengths (comments use a different field) before calling D3D.
static std::vector<DWORD> shader(Input& in, DWORD version) {
    auto code = in.blob<DWORD>();
    require(code.front() == version, "wrong shader version");
    for (size_t i = 1; i < code.size();) {
        DWORD token = code[i++];
        if (token == D3DVS_END() && i == code.size()) return code;
        DWORD op = token & D3DSI_OPCODE_MASK;
        require(op != D3DSIO_END, "early shader END");
        i += op == D3DSIO_COMMENT ? (token & D3DSI_COMMENTSIZE_MASK) >> D3DSI_COMMENTSIZE_SHIFT
                                 : (token & D3DSI_INSTLENGTH_MASK) >> D3DSI_INSTLENGTH_SHIFT;
    }
    throw std::runtime_error("missing shader END or truncated instruction");
}

static void programs(Input& in, Device dev, UINT stride) {
    auto elements = in.blob<D3DVERTEXELEMENT9>();
    constexpr D3DVERTEXELEMENT9 end = D3DDECL_END();
    require(elements.size() >= 2 && elements.size() <= MAXD3DDECLLENGTH + 1 &&
            !memcmp(&elements.back(), &end, sizeof end), "invalid vertex declaration or missing END");
    // D3DDECLTYPE_FLOAT1 through D3DDECLTYPE_FLOAT16_4, in SDK enum order.
    constexpr UINT sizes[D3DDECLTYPE_UNUSED] = {4, 8, 12, 16, 4, 4, 4, 8, 4, 4, 8, 4, 8, 4, 4, 4, 8};
    for (size_t i = 0; i + 1 < elements.size(); ++i) {
        const auto& e = elements[i];
        require(e.Stream == 0 && e.Type < D3DDECLTYPE_UNUSED && e.Offset + sizes[e.Type] <= stride,
                "vertex element outside stream 0 or stride");
    }
    auto vs = shader(in, D3DVS_VERSION(3, 0));
    auto ps = shader(in, D3DPS_VERSION(3, 0));
    ComPtr<IDirect3DVertexDeclaration9> decl;
    ComPtr<IDirect3DVertexShader9> vertex;
    ComPtr<IDirect3DPixelShader9> pixel;
    CHECK(dev->CreateVertexDeclaration(elements.data(), &decl));
    CHECK(dev->CreateVertexShader(vs.data(), &vertex));
    CHECK(dev->CreatePixelShader(ps.data(), &pixel));
    CHECK(dev->SetVertexDeclaration(decl.Get()));
    CHECK(dev->SetVertexShader(vertex.Get()));
    CHECK(dev->SetPixelShader(pixel.Get()));
    // The full SM3 float register files, in c-register order.
    float vc[256 * 4], pc[224 * 4];
    in.read(vc, sizeof vc);
    in.read(pc, sizeof pc);
    CHECK(dev->SetVertexShaderConstantF(0, vc, 256));
    CHECK(dev->SetPixelShaderConstantF(0, pc, 224));
}

// Only the defined D3DRENDERSTATETYPE ranges in d3d9types.h. The retail
// runtime can accept holes in the enum without reporting INVALIDCALL.
static bool renderState(UINT s) {
    return (s >= D3DRS_ZENABLE && s <= D3DRS_SHADEMODE) ||
           (s >= D3DRS_ZWRITEENABLE && s <= D3DRS_LASTPIXEL) ||
           (s >= D3DRS_SRCBLEND && s <= D3DRS_DESTBLEND) ||
           (s >= D3DRS_CULLMODE && s <= D3DRS_SPECULARENABLE) ||
           (s >= D3DRS_FOGCOLOR && s <= D3DRS_FOGDENSITY) || s == D3DRS_RANGEFOGENABLE ||
           (s >= D3DRS_STENCILENABLE && s <= D3DRS_TEXTUREFACTOR) ||
           (s >= D3DRS_WRAP0 && s <= D3DRS_LIGHTING) ||
           (s >= D3DRS_AMBIENT && s <= D3DRS_NORMALIZENORMALS) ||
           (s >= D3DRS_DIFFUSEMATERIALSOURCE && s <= D3DRS_EMISSIVEMATERIALSOURCE) ||
           s == D3DRS_VERTEXBLEND || s == D3DRS_CLIPPLANEENABLE ||
           (s >= D3DRS_POINTSIZE && s <= D3DRS_PATCHEDGESTYLE) ||
           (s >= D3DRS_DEBUGMONITORTOKEN && s <= D3DRS_COLORWRITEENABLE) ||
           (s >= D3DRS_TWEENFACTOR && s <= D3DRS_ANTIALIASEDLINEENABLE) ||
           (s >= D3DRS_MINTESSELLATIONLEVEL && s <= D3DRS_DEPTHBIAS) ||
           (s >= D3DRS_WRAP8 && s <= D3DRS_BLENDOPALPHA);
}

static void states(Input& in, Device dev, const std::vector<Texture>& textures) {
    for (UINT s = 0; s < 16; ++s) {
        UINT id = in.u32();
        require(id == UINT_MAX || id < textures.size(), "texture id out of range");
        CHECK(dev->SetTexture(s, id == UINT_MAX ? nullptr : textures[id].Get()));
    }
    for (UINT n = in.u32(); n; --n) {
        auto state = D3DRENDERSTATETYPE(in.u32());
        DWORD value = in.u32();
        require(renderState(state), "bad render state");
        // Coverage owns the stencil. Ignore even a captured STENCILENABLE=FALSE.
        if ((state >= D3DRS_STENCILENABLE && state <= D3DRS_STENCILWRITEMASK) ||
            (state >= D3DRS_TWOSIDEDSTENCILMODE && state <= D3DRS_CCW_STENCILFUNC)) continue;
        CHECK(dev->SetRenderState(state, value));
    }
    for (UINT n = in.u32(); n; --n) {
        UINT s = in.u32();
        auto state = D3DSAMPLERSTATETYPE(in.u32());
        DWORD value = in.u32();
        require(s < 16 && state >= D3DSAMP_ADDRESSU && state <= D3DSAMP_DMAPOFFSET, "bad sampler state");
        CHECK(dev->SetSamplerState(s, state, value));
    }
}

static void draw(Input& in, Device dev, const D3DCAPS9& caps, const std::vector<Texture>& textures) {
    UINT stride = in.u32(), indexSize = in.u32();
    require(stride && stride <= caps.MaxStreamStride, "invalid vertex stride");
    require(indexSize == 2 || indexSize == 4, "expected 16- or 32-bit indices");
    auto vertices = in.blob<BYTE>();
    auto indices = in.blob<BYTE>();
    require(vertices.size() % stride == 0 && indices.size() % (3 * indexSize) == 0,
            "incomplete vertex or triangle");
    UINT count = UINT(vertices.size() / stride);
    UINT triangles = UINT(indices.size() / (3 * indexSize));
    require(count - 1 <= caps.MaxVertexIndex && triangles <= caps.MaxPrimitiveCount, "draw exceeds device caps");
    for (size_t pos = 0; pos < indices.size(); pos += indexSize) {
        UINT idx = 0;
        memcpy(&idx, indices.data() + pos, indexSize);
        require(idx < count, "vertex index out of range");
    }
    programs(in, dev, stride);
    states(in, dev, textures);
    CHECK(dev->DrawIndexedPrimitiveUP(D3DPT_TRIANGLELIST, 0, count, triangles, indices.data(),
                                     indexSize == 2 ? D3DFMT_INDEX16 : D3DFMT_INDEX32,
                                     vertices.data(), stride));
}

static Surface target(Device dev, UINT w, UINT h, D3DFORMAT fmt) {
    Surface result;
    CHECK(dev->CreateRenderTarget(w, h, fmt, D3DMULTISAMPLE_NONE, 0, FALSE, &result, nullptr));
    return result;
}

// D24S8 isn't CPU-readable. Draw white where stencil == 1 into a second RT
// using the same depth surface. D3D9 pixel centres are integers.
static void coverage(Device dev, IDirect3DSurface9* mask, UINT w, UINT h) {
    CHECK(dev->SetRenderTarget(0, mask));
    CHECK(dev->Clear(0, nullptr, D3DCLEAR_TARGET, 0, 1, 0));
    CHECK(dev->SetRenderState(D3DRS_ZENABLE, FALSE));
    CHECK(dev->SetRenderState(D3DRS_ZWRITEENABLE, FALSE));
    CHECK(dev->SetRenderState(D3DRS_CULLMODE, D3DCULL_NONE));
    CHECK(dev->SetRenderState(D3DRS_STENCILFUNC, D3DCMP_EQUAL));
    CHECK(dev->SetRenderState(D3DRS_STENCILPASS, D3DSTENCILOP_KEEP));
    CHECK(dev->SetRenderState(D3DRS_LIGHTING, FALSE));
    CHECK(dev->SetVertexShader(nullptr));
    CHECK(dev->SetPixelShader(nullptr));
    CHECK(dev->SetFVF(D3DFVF_XYZRHW | D3DFVF_DIFFUSE));
    CHECK(dev->SetTextureStageState(0, D3DTSS_COLOROP, D3DTOP_SELECTARG1));
    CHECK(dev->SetTextureStageState(0, D3DTSS_COLORARG1, D3DTA_DIFFUSE));
    struct Vertex { float x, y, z = 0, rhw = 1; DWORD colour = 0xffffffff; };
    float r = float(w) - 0.5f, b = float(h) - 0.5f;
    Vertex quad[] = {{-0.5f, -0.5f}, {r, -0.5f}, {-0.5f, b}, {r, b}};
    CHECK(dev->DrawPrimitiveUP(D3DPT_TRIANGLESTRIP, 2, quad, sizeof(Vertex)));
}

static std::vector<char> readback(Device dev, IDirect3DSurface9* rt) {
    D3DSURFACE_DESC desc;
    CHECK(rt->GetDesc(&desc));
    Surface cpu;
    CHECK(dev->CreateOffscreenPlainSurface(desc.Width, desc.Height, desc.Format, D3DPOOL_SYSTEMMEM, &cpu, nullptr));
    CHECK(dev->GetRenderTargetData(rt, cpu.Get()));
    D3DLOCKED_RECT lock;
    CHECK(cpu->LockRect(&lock, nullptr, D3DLOCK_READONLY));
    const bool hdr = desc.Format == D3DFMT_A16B16G16R16F;
    const size_t stride = size_t(desc.Width) * (hdr ? 8 : 1);
    require(lock.Pitch > 0 && size_t(lock.Pitch) >= (hdr ? stride : 4 * stride), "short readback pitch");
    std::vector<char> pixels(stride * desc.Height);
    for (UINT y = 0; y < desc.Height; ++y) {
        const auto* row = static_cast<const char*>(lock.pBits) + size_t(y) * lock.Pitch;
        auto* dst = pixels.data() + y * stride;
        if (hdr) memcpy(dst, row, stride);
        else for (size_t x = 0; x < desc.Width; ++x) dst[x] = row[4 * x] != 0;
    }
    CHECK(cpu->UnlockRect());
    return pixels;
}

static void render(Input& in, const wchar_t* path) {
    UINT w = in.u32(), h = in.u32(), ntex = in.u32(), ndraw = in.u32();
    Window window;
    D3DCAPS9 caps;
    auto device = createDevice(window.handle, caps);
    Device dev = device.Get();
    dimensions(w, h, caps);
    std::vector<Texture> textures;
    for (UINT i = 0; i < ntex; ++i) {
        try {
            textures.push_back(texture(in, dev, caps));
        } catch (const std::exception& e) {
            throw std::runtime_error(std::format("texture {}: {}", i, e.what()));
        }
    }

    auto colour = target(dev, w, h, D3DFMT_A16B16G16R16F);
    auto mask = target(dev, w, h, D3DFMT_A8R8G8B8);
    Surface depth;
    CHECK(dev->CreateDepthStencilSurface(w, h, D3DFMT_D24S8, D3DMULTISAMPLE_NONE, 0, FALSE, &depth, nullptr));
    CHECK(dev->SetRenderTarget(0, colour.Get()));
    CHECK(dev->SetDepthStencilSurface(depth.Get()));
    D3DVIEWPORT9 viewport{0, 0, w, h, 0, 1};
    CHECK(dev->SetViewport(&viewport));
    CHECK(dev->SetRenderState(D3DRS_ZENABLE, D3DZB_TRUE));
    CHECK(dev->SetRenderState(D3DRS_ZWRITEENABLE, TRUE));
    CHECK(dev->SetRenderState(D3DRS_ZFUNC, D3DCMP_LESSEQUAL));
    CHECK(dev->SetRenderState(D3DRS_CULLMODE, D3DCULL_CW));
    CHECK(dev->SetRenderState(D3DRS_STENCILENABLE, TRUE));
    CHECK(dev->SetRenderState(D3DRS_STENCILFUNC, D3DCMP_ALWAYS));
    CHECK(dev->SetRenderState(D3DRS_STENCILREF, 1));
    CHECK(dev->SetRenderState(D3DRS_STENCILPASS, D3DSTENCILOP_REPLACE));
    // D3D9 defaults include opaque writes, stencil KEEP on failure and point sampling.
    ComPtr<IDirect3DStateBlock9> defaults;
    CHECK(dev->CreateStateBlock(D3DSBT_ALL, &defaults));
    CHECK(dev->Clear(0, nullptr, D3DCLEAR_TARGET | D3DCLEAR_ZBUFFER | D3DCLEAR_STENCIL, 0, 1, 0));
    CHECK(dev->BeginScene());
    for (UINT i = 0; i < ndraw; ++i) {
        try {
            draw(in, dev, caps, textures);
            CHECK(defaults->Apply());
        } catch (const std::exception& e) {
            throw std::runtime_error(std::format("draw {}: {}", i, e.what()));
        }
    }
    require(in.left == 0, "trailing input");
    coverage(dev, mask.Get(), w, h);
    CHECK(dev->EndScene());
    // A lost D3D9 device can silently discard draws. We never Present.
    CHECK(dev->TestCooperativeLevel());
    auto hdr = readback(dev, colour.Get());
    auto coverageBytes = readback(dev, mask.Get());
    CHECK(dev->TestCooperativeLevel());
    std::ofstream out(path, std::ios::binary);
    require(out.good(), "cannot open output");
    out.write(hdr.data(), std::streamsize(hdr.size()));
    out.write(coverageBytes.data(), std::streamsize(coverageBytes.size()));
    out.close();
    require(out.good(), "output close failed");
}

int wmain(int argc, wchar_t** argv) {
    if (argc != 3) {
        std::fprintf(stderr, "usage: render.exe input.bin output.bin\n");
        return 2;
    }
    try {
        Input in(argv[1]);
        render(in, argv[2]);
        return 0;
    } catch (const std::exception& e) {
        std::fprintf(stderr, "render: %s\n", e.what());
        return 1;
    }
}
