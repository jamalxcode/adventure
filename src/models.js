// Characters and scenery come from Blender (tools/blender/*.py): realistic models with baked PBR textures
// (colour with ambient occlusion, normal and roughness maps). Each model is a tree of named pivots
// (legs, arms, wings, tail, jaw...) that the functions below animate.
import {
  MeshBuilder, TransformNode, Color3, PBRMaterial, Texture, LoadAssetContainerAsync
} from '@babylonjs/core';
import '@babylonjs/loaders/glTF/2.0/glTFLoader.js';

const MODEL_FILES = ['hero', 'dragon', 'karl', 'sorcerer', 'tree', 'pine', 'rock0', 'rock1', 'grass'];
const lin = hex => Color3.FromHexString(hex).toLinearSpace();

export async function loadModels(scene, onProgress) {
  const out = {};
  let done = 0;
  await Promise.all(MODEL_FILES.map(async name => {
    out[name] = await LoadAssetContainerAsync('/models/' + name + '.glb', scene);
    onProgress?.(++done / MODEL_FILES.length);
  }));
  return out;
}

export function makeKit(scene, shadows) {
  const cache = {}, texCache = {};
  // Physically based materials, lit by the sky environment.
  const mat = (hex, glow = 0, alpha = 1, opt = {}) => {
    const id = [hex, glow, alpha, opt.metal || 0, opt.rough ?? 0.6].join('|');
    if (cache[id]) return cache[id];
    const m = new PBRMaterial('m' + id, scene);
    m.albedoColor = lin(hex);
    m.metallic = opt.metal || 0;
    m.roughness = opt.rough ?? 0.6;
    if (glow) m.emissiveColor = lin(hex).scale(glow * 1.6);
    if (alpha < 1) m.alpha = alpha;
    return (cache[id] = m);
  };
  const metal = (hex, glow = 0) => mat(hex, glow, 1, { metal: 1, rough: 0.28 });
  // Tiling texture set baked in Blender: /textures/<name>.jpg + <name>_n.jpg
  const tex = (name, tint = '#FFFFFF', opt = {}) => {
    const id = name + tint + JSON.stringify(opt);
    if (texCache[id]) return texCache[id];
    const m = new PBRMaterial('t' + id, scene);
    m.albedoTexture = new Texture('/textures/' + name + '.jpg', scene);
    m.bumpTexture = new Texture('/textures/' + name + '_n.jpg', scene);
    m.bumpTexture.level = opt.bump ?? 1;
    m.invertNormalMapY = true;
    m.albedoColor = lin(tint);
    m.metallic = 0; m.roughness = opt.rough ?? 0.85;
    const s = opt.scale || 1;
    for (const t of [m.albedoTexture, m.bumpTexture]) { t.uScale = s; t.vScale = s; }
    return (texCache[id] = m);
  };
  const finish = (m, parent, hex, cast = true, glow = 0) => {
    if (parent) m.parent = parent;
    m.material = typeof hex === 'string' ? mat(hex, glow) : hex;
    m.receiveShadows = true;
    if (cast && shadows) shadows.addShadowCaster(m);
    return m;
  };
  const node = (name, parent, x = 0, y = 0, z = 0) => {
    const n = new TransformNode(name, scene); if (parent) n.parent = parent; n.position.set(x, y, z); return n;
  };
  const box = (name, w, h, d, parent, x, y, z, hex, opt = {}) => {
    const m = MeshBuilder.CreateBox(name, { width: w, height: h, depth: d }, scene);
    m.position.set(x, y, z); return finish(m, parent, hex, opt.cast !== false, opt.glow);
  };
  const ball = (name, dia, parent, x, y, z, hex, opt = {}) => {
    const m = MeshBuilder.CreateSphere(name, { diameter: dia, segments: opt.seg || 14 }, scene);
    m.position.set(x, y, z); if (opt.scale) m.scaling.set(...opt.scale);
    return finish(m, parent, hex, opt.cast !== false, opt.glow);
  };
  const cyl = (name, top, bottom, h, parent, x, y, z, hex, opt = {}) => {
    const m = MeshBuilder.CreateCylinder(name, { diameterTop: top, diameterBottom: bottom, height: h, tessellation: opt.tess || 16 }, scene);
    m.position.set(x, y, z); return finish(m, parent, hex, opt.cast !== false, opt.glow);
  };
  return { scene, shadows, mat, metal, tex, node, box, ball, cyl, finish };
}

// World-space texture coordinates, so a tiling texture keeps the same scale on every wall and floor.
export function worldUV(mesh, tile = 3) {
  const pos = mesh.getVerticesData('position'), nrm = mesh.getVerticesData('normal');
  if (!pos || !nrm) return mesh;
  const o = mesh.position, uv = [];
  for (let i = 0; i < pos.length; i += 3) {
    const x = pos[i] + o.x, y = pos[i + 1] + o.y, z = pos[i + 2] + o.z;
    const ax = Math.abs(nrm[i]), ay = Math.abs(nrm[i + 1]), az = Math.abs(nrm[i + 2]);
    if (ay >= ax && ay >= az) uv.push(x / tile, z / tile);
    else if (ax >= az) uv.push(z / tile, y / tile);
    else uv.push(x / tile, y / tile);
  }
  mesh.setVerticesData('uv', uv);
  return mesh;
}

// ---------- model instances ----------

// Clone a loaded model into the scene under a game-controlled root node.
function instance(kit, container, name, { cloneMaterials = false, cast = true } = {}) {
  const root = new TransformNode(name, kit.scene);
  const inst = container.instantiateModelsToScene(n => n, cloneMaterials, { doNotInstantiate: true });
  const gl = inst.rootNodes[0];
  gl.parent = root;
  const nodes = {};
  for (const n of gl.getDescendants(false)) nodes[n.name] = n;
  const meshes = gl.getChildMeshes(false).filter(m => m.getTotalVertices() > 0);
  for (const m of meshes) {
    m.receiveShadows = true;
    if (cast && kit.shadows) kit.shadows.addShadowCaster(m);
  }
  return { root, nodes, meshes };
}

// glTF pivots: use Euler angles. The glTF import mirrors X (right- to left-handed), so a turn about
// Y or Z is negated here; turns about X are unchanged.
function pivot(n) { if (!n) return null; n.rotationQuaternion = null; n.rotation.set(0, 0, 0); return n; }
const turn = (n, x = 0, y = 0, z = 0) => { if (n) n.rotation.set(x, -y, -z); };

export function makeHero(kit, models) {
  const { root, nodes, meshes } = instance(kit, models.hero, 'hero');
  const p = { root, meshes, body: pivot(nodes['hero-body']), head: pivot(nodes.head), cape: pivot(nodes.cape) };
  for (const s of ['L', 'R']) { p['arm' + s] = pivot(nodes['shoulder' + s]); p['leg' + s] = pivot(nodes['hip' + s]); }
  p.hand = nodes.carry; p.sword = nodes['sword-slot'];
  return p;
}

export function animateHero(p, s) {
  // s: { moving, speed, time, attack (0..1 or -1), dodge (0..1 or -1), carrying, hurt }
  const fast = s.speed > 5;
  const swing = s.moving ? Math.sin(s.time * (fast ? 14 : 10)) * (fast ? 0.85 : 0.6) : 0;
  turn(p.legL, swing); turn(p.legR, -swing);
  turn(p.armL, -swing * 0.8, 0, -0.06);
  turn(p.armR, s.carrying ? -0.9 : swing * 0.8, 0, 0.06);
  p.body.position.y = s.moving ? Math.abs(Math.sin(s.time * 10)) * 0.06 : Math.sin(s.time * 2) * 0.01;
  turn(p.head, s.hurt ? 0.25 : 0, 0, s.moving ? Math.sin(s.time * 5) * 0.03 : Math.sin(s.time * 1.3) * 0.02);
  turn(p.cape, s.moving ? 0.3 + Math.abs(swing) * 0.15 : 0.04 + Math.sin(s.time * 1.7) * 0.03);
  let by = 0, bx = 0;
  if (s.attack >= 0) {
    const a = s.attack;
    turn(p.armR, a < 0.35 ? -2.7 * (a / 0.35) : -2.7 + 3.5 * ((a - 0.35) / 0.65), 0, 0.1);
    by = Math.sin(a * Math.PI) * 0.5;
  }
  if (s.dodge >= 0) { bx = s.dodge * Math.PI * 2; p.body.position.y = 0.3 * Math.sin(s.dodge * Math.PI); }
  turn(p.body, bx, by, 0);
}

// Dragons share one model; each gets its own colour atlas and glowing eyes.
const EYE = { calm: '#FFC93C', angry: '#FF4A1C', happy: '#7CFF9A', dazed: '#B9C6FF' };
export function makeDragon(kit, models, def) {
  const { root, nodes, meshes } = instance(kit, models.dragon, def.id + '-dragon', { cloneMaterials: true });
  const skin = meshes.find(m => m.material?.name.startsWith('dragon') && !m.name.startsWith('eye'))?.material;
  if (skin && def.id !== 'gold') skin.albedoTexture = new Texture(`/textures/dragon_${def.id}.jpg`, kit.scene, false, false);
  const eyeMat = new PBRMaterial(def.id + '-eye', kit.scene);
  eyeMat.albedoColor = Color3.Black(); eyeMat.roughness = 0.2;
  meshes.filter(m => m.name.startsWith('eye')).forEach(m => { m.material = eyeMat; });
  const marker = kit.cyl('marker', 0.6, 0, 0.8, root, 0, 5.2, 0, '#FFD54A', { glow: 0.8, cast: false, tess: 8 });
  marker.isPickable = false;
  return {
    root, def, marker, eyeMat, meshes,
    legs: [0, 1, 2, 3].map(i => pivot(nodes['leg' + i])),
    body: pivot(nodes.dbody), neck: pivot(nodes.neck), head: pivot(nodes.dhead), jaw: pivot(nodes.jaw),
    wings: [['L', -1], ['R', 1]].map(([n, s]) => ({ w: pivot(nodes['wing' + n]), s })),
    tail: [0, 1, 2, 3].map(i => pivot(nodes['tail' + i]))
  };
}

export function animateDragon(m, d, time, kit) {
  const st = d.state, chasing = st === 'chase';
  const happy = st === 'friendly', angry = ['alert', 'chase', 'windup'].includes(st);
  const flap = Math.sin(time * (chasing ? 8 : 2.2));
  m.wings.forEach(({ w, s }) => turn(w, 0, s * (chasing ? 0.2 : 0.55) - s * flap * (chasing ? 0.35 : 0.08), s * (chasing ? 0.35 * flap : 0.05)));
  const walking = ['chase', 'return', 'friendly', 'idle'].includes(st) && d.moving;
  const pace = chasing ? 9 : 6;
  m.legs.forEach((leg, i) => turn(leg, walking ? Math.sin(time * pace + (i % 2 ? Math.PI : 0) + (i > 1 ? Math.PI : 0)) * 0.45 : 0));
  m.tail.forEach((seg, i) => turn(seg, Math.sin(time * 1.3 - i) * 0.05, Math.sin(time * (happy ? 5 : 2.2) - i * 0.7) * (happy ? 0.35 : 0.2)));
  const wind = st === 'windup' ? Math.min(1, d.t / 0.7) : 0;
  turn(m.neck, st === 'windup' ? -0.35 * wind : st === 'recover' ? 0.3 : Math.sin(time * 1.1) * 0.04, angry ? 0 : Math.sin(time * 0.5) * 0.15);
  turn(m.head, st === 'windup' ? 0.3 * wind : 0, 0, happy ? Math.sin(time * 2) * 0.12 : st === 'stunned' ? Math.sin(time * 10) * 0.2 : 0);
  turn(m.jaw, st === 'windup' ? 0.55 * wind : angry ? 0.12 + Math.sin(time * 6) * 0.05 : happy ? 0.18 : 0.02);
  m.body.position.y = chasing ? Math.abs(Math.sin(time * 9)) * 0.12 : Math.sin(time * 1.5) * 0.03;
  turn(m.body, 0, 0, st === 'stunned' ? Math.sin(time * 18) * 0.1 : 0);
  const eye = happy ? EYE.happy : st === 'stunned' ? EYE.dazed : angry ? EYE.angry : EYE.calm;
  if (m._eye !== eye) { m._eye = eye; m.eyeMat.emissiveColor = lin(eye).scale(3); }
  const mk = m.marker;
  mk.setEnabled(['alert', 'windup', 'friendly', 'stunned', 'chase'].includes(st));
  mk.material = kit.mat(st === 'windup' ? '#FF3B30' : happy ? '#5BE37D' : st === 'stunned' ? '#B9C6FF' : '#FFD54A', 0.9);
  mk.position.y = 5.2 + Math.sin(time * 5) * 0.15;
  const sc = st === 'windup' ? 1 + wind * 0.5 : 1;
  mk.scaling.set(sc, sc, sc);
  if (st === 'defeated') {
    m.root.rotation.z = Math.min(Math.PI / 2, d.t * 2);
    m.root.position.y = -Math.max(0, d.t - 1) * 0.8;
    if (d.t > 3) m.root.setEnabled(false);
  }
}

// Karl the Kameleon: a chameleon whose skin shifts colour; nearly invisible unless close.
export function makeKarl(kit, models) {
  const { root, nodes, meshes } = instance(kit, models.karl, 'karl');
  const skin = meshes.find(m => m.material?.name.startsWith('karl'))?.material;
  // Keep sky reflections from showing through when Karl fades out.
  for (const m of meshes) if (m.material) { m.material.useRadianceOverAlpha = false; m.material.useSpecularOverAlpha = false; }
  return {
    root, parts: meshes, skin, body: pivot(nodes.kbody),
    eyes: [pivot(nodes.keyeL), pivot(nodes.keyeR)], legs: [0, 1, 2, 3].map(i => pivot(nodes['kleg' + i])), tail: pivot(nodes.ktail)
  };
}

export function animateKarl(m, karl, time, visibility) {
  m.parts.forEach(p => { p.visibility = visibility; });
  if (m.skin) m.skin.albedoColor = Color3.FromHSV(80 + Math.sin(time * 0.7) * 60, 0.45, 1);
  m.eyes.forEach((e, i) => turn(e, Math.sin(time * 1.7 + i * 2) * 0.4, Math.sin(time * 2.3 + i) * 0.6, 0));
  const running = karl.state === 'flee' || karl.state === 'stalk';
  m.body.position.y = running ? Math.abs(Math.sin(time * 14)) * 0.06 : 0;
  m.legs.forEach((l, i) => turn(l, running ? Math.sin(time * 14 + (i % 2 ? Math.PI : 0) + (i > 1 ? Math.PI : 0)) * 0.6 : 0));
  turn(m.tail, Math.sin(time * 1.5) * 0.15);
  turn(m.body, 0, 0, karl.state === 'stunned' ? Math.sin(time * 20) * 0.2 : 0);
}

// The Shadow Sorcerer: a hooded figure in dark robes with glowing eyes and a staff.
export function makeSorcerer(kit, models) {
  const { root, nodes, meshes } = instance(kit, models.sorcerer, 'sorcerer');
  const body = pivot(nodes.sbody);
  const orb = meshes.find(m => m.name.startsWith('orb'));
  const shield = kit.ball('shield', 5, root, 0, 2, 0, '#8E6BFF', { cast: false, seg: 24 });
  shield.material = kit.mat('#8E6BFF', 0.6, 0.25); shield.isPickable = false;
  return { root, body, staff: pivot(nodes.staff), orb, shield };
}

// Scenery props: a fresh copy of a tree or rock (geometry and textures are shared).
export function makeProp(kit, models, kind, x, z, scale = 1, ry = 0) {
  const { root, meshes } = instance(kit, models[kind], kind);
  root.position.set(x, 0, z); root.scaling.setAll(scale); root.rotation.y = ry;
  root.computeWorldMatrix(true);
  meshes.forEach(m => { m.computeWorldMatrix(true); m.freezeWorldMatrix(); });
  return { root, meshes, leaves: meshes.find(m => m.name.startsWith('leaves')), trunk: meshes.find(m => m.name.startsWith('trunk')) };
}
