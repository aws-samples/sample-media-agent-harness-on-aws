// Not named base-images.json: Node resolves require('./base-images') to a same-named .json before ts-node's .ts.
import * as pinned from './base-image-pins.json';

/**
 * The base images the harness builds on, pinned by full version tag AND index digest, so rebuilding a
 * commit cannot pick up a different base (a floating `python:3.13-slim` is replaced under the same name
 * whenever upstream ships a patch). The list lives in base-image-pins.json, which
 * agent/scripts/lock_requirements.py also reads: the requirement locks are resolved in these images.
 *
 *  - node22: ui/proxy.Dockerfile and the SPA build.
 *  - python313: agent/capability.Dockerfile, the runtime-zip lock resolution, CI's deploy-deps job.
 *  - python312: agent/graph.Dockerfile (lance-graph needs glibc >= 2.39, so trixie).
 *  - amazonlinux2023: infra/lib/distribution/ffmpeg/Dockerfile's build stage.
 */
export const BASE_IMAGES = {
  node22: pinned.node22,
  python313: pinned.python313,
  python312: pinned.python312,
  amazonlinux2023: pinned.amazonlinux2023,
} as const;
