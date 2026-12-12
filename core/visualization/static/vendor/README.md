# Vendored browser libraries

These are the renderer libraries the workbench serves to a generated
visualization. They are here, on disk, on purpose:

- a visualization works with the network unplugged, and
- a visualization cannot reach a CDN, which means it cannot phone anywhere.

Every file here was fetched once, from the publisher's own distribution,
and is served from this folder afterwards. Nothing in this folder is
fetched at runtime.

| File | Version | Size | Licence | Used for |
|---|---|---|---|---|
| `three.module.js` | three.js r160.1 | 1,272,972 B | MIT | 3D scenes |
| `OrbitControls.js` | three.js r160.1 | 30,973 B | MIT | the camera control for three.js |
| `matter.min.js` | matter-js 0.19.0 | 80,807 B | MIT | rigid-body physics |
| `p5.min.js` | p5.js 1.9.4 | 1,034,532 B | LGPL-2.1 | 2D generative work |
| `plotly-basic.min.js` | plotly.js 2.29.1 (basic) | 1,008,659 B | MIT | charts and telemetry |
| `cytoscape.min.js` | cytoscape.js 3.30.2 | 373,304 B | MIT | node and relationship graphs |
| `RoomEnvironment.js` | three.js r160.1 | 3,735 B | MIT | the environment map the kit lights scenes with |
| `RoundedBoxGeometry.js` | three.js r160.1 | 4,625 B | MIT | boxes with rounded edges, for machined parts |
| `GLTFLoader.js` | three.js r160.1 | 108,522 B | MIT | loading a `.glb` a project folder supplies |

Total: about 3.9 MB.

### The workbench's own two files

These are not a library from elsewhere. They are this project's own code,
and they live here because the browser has to fetch them from somewhere
the workbench serves.

| File | Size | What it is |
|---|---|---|
| `jarvis-three-kit.js` | 37,123 B | the drawing: the renderer, the lights, the materials, the geometry vocabulary |
| `jarvis-workbench.js` | 27,653 B | what the drawing means: the assembly, the hierarchy, the explode, section, select, labels, measure and quality commands |

Together they are what a generated scene is built on, so that the model
writes the machine and not the lighting.

Three.js is an ES module. It is loaded through an import map that the
generated page declares:

    <script type="importmap">
    {"imports": {"three": "/vendor/three.module.js"}}
    </script>

and OrbitControls imports from `three` through that same map, which is
why it is served next to it rather than beside the page.

The workbench's own two files are ES modules too, and they import from
`three` through the same map.

The licences are the publishers' own. MIT requires the notice to be
kept, which it is - each file carries its own copyright header. p5.js is
LGPL-2.1, which is why it is served as a separate file rather than
bundled into anything here.

If a file is missing, the workbench does not fail: `registry.vendor_available()`
reports it, the generator falls back to plain Canvas 2D, and the
visualization is still written.
