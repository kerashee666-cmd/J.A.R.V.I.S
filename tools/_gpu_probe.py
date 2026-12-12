
import asyncio, json
from playwright.async_api import async_playwright

PROBE = """() => {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl2') || c.getContext('webgl');
    if (!gl) { return 'no WebGL'; }
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const name = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
    return String(name || 'WebGL');
}"""

SETS = {
  "plain": [],
  "d3d11": ["--use-angle=d3d11", "--enable-gpu"],
  "gpu_only": ["--enable-gpu"],
  "gl_angle": ["--use-gl=angle", "--use-angle=d3d11", "--enable-gpu", "--ignore-gpu-blocklist"],
}

async def main():
    for name, extra in SETS.items():
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True, args=extra, chromium_sandbox=False)
                page = await browser.new_page()
                await page.goto("about:blank")
                r = await page.evaluate(PROBE)
                print(name, "->", r)
                await browser.close()
        except Exception as e:
            print(name, "-> ERROR", str(e)[:160])

asyncio.run(main())
