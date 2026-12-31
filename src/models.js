// Characters and scenery come from Blender (tools/blender/*.py): realistic models with baked PBR textures
// (colour with ambient occlusion, normal and roughness maps). Each model is a tree of named pivots
// (legs, arms, wings, tail, jaw...) that the functions below animate.
import {
  MeshBuilder, TransformNode, Color3, PBRMaterial, Texture, LoadAssetContainerAsync, Quaternion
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

// Skeleton joints (skinned models). Their rest orientations are arbitrary, so a pose is given as turns about
// the character's own axes (x: pitch, y: turn, z: lean, same signs as `turn`) and converted into the joint's frame.
function rig(nodes, refName, names) {
  const ref = nodes[refName], out = {};
  for (const name of names) {
    const n = nodes[name];
    if (!n) continue;
    const rest = n.rotationQuaternion ? n.rotationQuaternion.clone() : Quaternion.FromEulerVector(n.rotation);
    let P = Quaternion.Identity();
    for (let a = n.parent; a && a !== ref; a = a.parent) P = (a.rotationQuaternion || Quaternion.FromEulerVector(a.rotation)).multiply(P);
    out[name] = { n, rest, P, Pinv: Quaternion.Inverse(P) };
  }
  return out;
}
const pose = (j, x = 0, y = 0, z = 0) => {
  if (!j) return;
  j.n.rotationQuaternion = j.Pinv.multiply(Quaternion.FromEulerAngles(x, -y, -z)).multiply(j.P).multiply(j.rest);
};

const HERO_JOINTS = ['hips', 'spine', 'chest', 'neck', 'head', 'cape1', 'cape2',
  ...['L', 'R'].flatMap(s => ['upArm', 'foreArm', 'hand', 'thigh', 'shin', 'foot'].map(b => b + s))];
export function makeHero(kit, models) {
  const { root, nodes, meshes } = instance(kit, models.hero, 'hero');
  return { root, meshes, body: pivot(nodes.hero), j: rig(nodes, 'hero', HERO_JOINTS), hand: nodes.carry, sword: nodes['sword-slot'] };
}

export function animateHero(p, s) {
  // s: { moving, speed, time, attack (0..1 or -1), dodge (0..1 or -1), carrying, hurt }
  const j = p.j, fast = s.speed > 5, t = s.time * (fast ? 13 : 9.5);
  const amp = s.moving ? (fast ? 0.75 : 0.55) : 0;
  const swing = Math.sin(t) * amp;
  // Legs: thigh swings, the knee bends while the leg travels forward, the foot stays level-ish.
  const knee = ph => s.moving ? Math.max(0, Math.sin(ph + 1.2)) * (fast ? 1.1 : 0.8) : 0.04;
  pose(j.thighL, swing); pose(j.shinL, knee(t)); pose(j.footL, -swing * 0.3 - knee(t) * 0.3);
  pose(j.thighR, -swing); pose(j.shinR, knee(t + Math.PI)); pose(j.footR, swing * 0.3 - knee(t + Math.PI) * 0.3);
  const breathe = Math.sin(s.time * 2) * 0.02;
  p.body.position.y = s.moving ? Math.abs(Math.cos(t)) * 0.05 : 0;
  pose(j.hips, 0, Math.sin(t) * 0.08 * amp, 0);
  pose(j.spine, s.moving ? 0.06 : breathe * 0.5, -Math.sin(t) * 0.1 * amp, 0);
  pose(j.chest, breathe, -Math.sin(t) * 0.06 * amp, 0);
  pose(j.neck, s.hurt ? 0.15 : 0, 0, 0);
  pose(j.head, s.hurt ? 0.2 : -0.04, Math.sin(s.time * 0.6) * (s.moving ? 0.05 : 0.2), s.moving ? Math.sin(t * 0.5) * 0.03 : 0);
  // Arms swing against the legs; elbows stay a little bent.
  pose(j.upArmL, -swing * 0.9, 0, -0.08); pose(j.foreArmL, -0.25 - Math.max(0, -swing) * 0.4); pose(j.handL, 0);
  let ar = [swing * 0.9, 0, 0.08], fr = -0.25 - Math.max(0, swing) * 0.4;
  if (s.carrying) { ar = [-0.7, 0, 0.12]; fr = -0.9; }
  if (s.attack >= 0) {
    const a = s.attack, up = a < 0.35 ? a / 0.35 : 1 - (a - 0.35) / 0.65;
    ar = [a < 0.35 ? -2.6 * up : -2.6 + 3.3 * ((a - 0.35) / 0.65), 0, 0.15]; fr = -0.4 * up;
    pose(j.spine, 0, Math.sin(a * Math.PI) * 0.45, 0);
  }
  pose(j.upArmR, ...ar); pose(j.foreArmR, fr); pose(j.handR, 0);
  // The cloak streams out behind while moving and sways gently at rest.
  pose(j.cape1, s.moving ? 0.22 + Math.abs(swing) * 0.15 : 0.05 + Math.sin(s.time * 1.7) * 0.03, 0, Math.sin(s.time * 2.3) * 0.04);
  pose(j.cape2, s.moving ? 0.14 + Math.sin(t * 2) * 0.1 : 0.02 + Math.sin(s.time * 2.1) * 0.04);
  turn(p.body, s.dodge >= 0 ? s.dodge * Math.PI * 2 : 0, 0, 0);
  if (s.dodge >= 0) p.body.position.y = 0.3 * Math.sin(s.dodge * Math.PI);
}

// Dragons share one model; each gets its own colour atlas and glowing eyes.
const EYE = { calm: '#FFC93C', angry: '#FF4A1C', happy: '#7CFF9A', dazed: '#B9C6FF' };
const DRAGON_JOINTS = ['droot', 'dchest', 'dneck0', 'dneck1', 'dneck2', 'dhead', 'djaw', 'dtail0', 'dtail1', 'dtail2', 'dtail3', 'dtail4',
  ...['L', 'R'].flatMap(s => ['dwing0', 'dwing1', 'dwf'].flatMap(b => b === 'dwf' ? [0, 1, 2, 3].map(k => b + s + k) : [b + s])),
  ...[0, 1, 2, 3].flatMap(i => ['a', 'b', 'c', 'd'].map(n => `dleg${i}${n}`))];
export function makeDragon(kit, models, def) {
  const { root, nodes, meshes } = instance(kit, models.dragon, def.id + '-dragon', { cloneMaterials: true });
  const skin = meshes.find(m => m.material?.name.startsWith('dragon') && !m.name.startsWith('eye'))?.material;
  if (skin && def.id !== 'gold') skin.albedoTexture = new Texture(`/textures/dragon_${def.id}.jpg`, kit.scene, false, false);
  const eyeMat = new PBRMaterial(def.id + '-eye', kit.scene);
  eyeMat.albedoColor = Color3.Black(); eyeMat.roughness = 0.2;
  meshes.filter(m => m.name.startsWith('eye')).forEach(m => { m.material = eyeMat; });
  const collar = meshes.find(m => m.name.startsWith('collar'));
  const marker = kit.cyl('marker', 0.6, 0, 0.8, root, 0, 5.2, 0, '#FFD54A', { glow: 0.8, cast: false, tess: 8 });
  marker.isPickable = false;
  return { root, def, marker, eyeMat, meshes, collar, body: pivot(nodes.dbody), j: rig(nodes, 'dragon', DRAGON_JOINTS) };
}

export function animateDragon(m, d, time, kit) {
  const j = m.j, st = d.state, chasing = st === 'chase';
  const happy = st === 'friendly', angry = ['alert', 'chase', 'windup'].includes(st);
  const wind = st === 'windup' ? Math.min(1, d.t / 0.7) : 0;
  if (m.collar) m.collar.setEnabled(!happy);
  // Wings: folded along the body at rest, half open and beating when chasing, spread wide on the windup.
  const open = chasing ? 0.8 : st === 'windup' ? 0.7 + wind * 0.3 : happy ? 0.6 : angry ? 0.6 : 0.45;
  const flap = Math.sin(time * (chasing ? 7 : 1.8));
  for (const [n, s] of [['L', -1], ['R', 1]]) {
    const beat = chasing ? flap * 0.45 : flap * 0.05;
    pose(j['dwing0' + n], 0.05, s * (1 - open) * 0.7, s * (0.1 + beat - (1 - open) * 0.2));
    pose(j['dwing1' + n], 0, -s * (1 - open) * 0.25, -s * (1 - open) * 0.3 + s * beat * 0.4);
    for (let k = 0; k < 4; k++) pose(j['dwf' + n + k], 0, 0, -s * (1 - open) * 0.12);
  }
  // Legs: diagonal pairs step together; knees and hocks bend while each foot travels forward.
  const walking = ['chase', 'return', 'friendly', 'idle'].includes(st) && d.moving;
  const t = time * (chasing ? 9 : 6), amp = walking ? (chasing ? 0.55 : 0.4) : 0;
  for (let i = 0; i < 4; i++) {
    const ph = t + (i === 0 || i === 3 ? 0 : Math.PI), sw = Math.sin(ph) * amp, lift = walking ? Math.max(0, Math.cos(ph)) * amp : 0;
    if (i < 2) { pose(j[`dleg${i}a`], sw); pose(j[`dleg${i}b`], -lift * 0.9); pose(j[`dleg${i}d`], lift * 0.6 - sw * 0.3); }
    else { pose(j[`dleg${i}a`], sw); pose(j[`dleg${i}b`], lift * 0.8); pose(j[`dleg${i}c`], -lift * 0.9); pose(j[`dleg${i}d`], lift * 0.4 - sw * 0.3); }
  }
  // Spine: breathing, a sway with the stride, a crouch before striking.
  const breathe = Math.sin(time * 1.5);
  m.body.position.y = chasing ? Math.abs(Math.sin(t)) * 0.12 : breathe * 0.03 - wind * 0.15;
  pose(j.droot, wind * 0.08, Math.sin(t) * 0.04 * (amp > 0 ? 1 : 0), st === 'stunned' ? Math.sin(time * 18) * 0.1 : 0);
  pose(j.dchest, breathe * 0.02 - wind * 0.1, -Math.sin(t) * 0.05 * (amp > 0 ? 1 : 0), 0);
  // Neck: rears back on the windup, lunges on the strike, looks around when calm.
  const look = angry ? 0 : Math.sin(time * 0.5) * 0.2;
  const rear = st === 'windup' ? -0.3 * wind : st === 'recover' ? 0.25 : Math.sin(time * 1.1) * 0.04;
  pose(j.dneck0, rear * 0.6, look * 0.4, 0);
  pose(j.dneck1, rear * 0.5, look * 0.4, 0);
  pose(j.dneck2, rear * 0.4 + (angry ? 0.12 : 0), look * 0.3, happy ? Math.sin(time * 2) * 0.08 : 0);
  pose(j.dhead, st === 'windup' ? 0.35 * wind : angry ? 0.1 : 0, 0, happy ? Math.sin(time * 2) * 0.12 : st === 'stunned' ? Math.sin(time * 10) * 0.2 : 0);
  pose(j.djaw, st === 'windup' ? 0.6 * wind : angry ? 0.15 + Math.sin(time * 6) * 0.06 : happy ? 0.2 : 0.03 + Math.max(0, breathe) * 0.03);
  // Tail: a travelling wave, faster and wider when happy, lashing when angry.
  const tf = happy ? 5 : angry ? 3.5 : 1.6, ta = happy ? 0.22 : angry ? 0.16 : 0.09;
  for (let k = 0; k < 5; k++) pose(j['dtail' + k], Math.sin(time * 1.2 - k) * 0.03 + (k === 0 ? 0.05 : 0), Math.sin(time * tf - k * 0.8) * ta, 0);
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
const KARL_JOINTS = ['kspine', 'khead', 'keyeL', 'keyeR', ...[0, 1, 2, 3].flatMap(i => ['kleg' + i, 'kfoot' + i]), 'ktail0', 'ktail1', 'ktail2', 'ktail3'];
export function makeKarl(kit, models) {
  const { root, nodes, meshes } = instance(kit, models.karl, 'karl');
  const skin = meshes.find(m => m.material?.name.startsWith('karl'))?.material;
  // Keep sky reflections from showing through when Karl fades out.
  for (const m of meshes) if (m.material) { m.material.useRadianceOverAlpha = false; m.material.useSpecularOverAlpha = false; }
  return { root, parts: meshes, skin, body: pivot(nodes.karl), j: rig(nodes, 'karl', KARL_JOINTS) };
}

export function animateKarl(m, karl, time, visibility) {
  const j = m.j;
  m.parts.forEach(p => { p.visibility = visibility; });
  if (m.skin) m.skin.albedoColor = Color3.FromHSV(80 + Math.sin(time * 0.7) * 60, 0.45, 1);
  // Each eye swivels on its own, like a real chameleon.
  pose(j.keyeL, Math.sin(time * 1.3) * 0.35, Math.sin(time * 0.9 + Math.sin(time * 0.37) * 3) * 0.7, 0);
  pose(j.keyeR, Math.sin(time * 1.1 + 2) * 0.35, Math.sin(time * 0.7 + 1 + Math.cos(time * 0.29) * 3) * 0.7, 0);
  const running = karl.state === 'flee' || karl.state === 'stalk';
  const t = time * (running ? 13 : 4), walk = running ? 0.6 : 0.12;
  [0, 1, 2, 3].forEach(i => {
    const ph = t + (i === 0 || i === 3 ? 0 : Math.PI);
    pose(j['kleg' + i], Math.sin(ph) * walk, 0, 0);
    pose(j['kfoot' + i], -Math.sin(ph) * walk * 0.6 + Math.max(0, Math.cos(ph)) * walk * 0.5, 0, 0);
  });
  m.body.position.y = running ? Math.abs(Math.sin(t)) * 0.05 : 0;
  pose(j.kspine, 0, Math.sin(t) * 0.08 * (running ? 1 : 0.3), karl.state === 'stunned' ? Math.sin(time * 20) * 0.2 : 0);
  pose(j.khead, Math.sin(time * 0.8) * 0.06, -Math.sin(t) * 0.06, 0);
  const curl = Math.sin(time * 0.9) * 0.12 + (running ? 0.2 : 0);
  ['ktail0', 'ktail1', 'ktail2', 'ktail3'].forEach((n, i) => pose(j[n], curl * (i + 1) * 0.35, Math.sin(time * 1.4 - i) * 0.05, 0));
}

// The Shadow Sorcerer: a hooded figure in dark robes with glowing eyes and a staff.
const SORC_JOINTS = ['sroot', 'sspine', 'schest', 'shead', 'shem0', 'shem1',
  ...['L', 'R'].flatMap(s => ['sUpArm', 'sForeArm', 'sHand'].map(b => b + s))];
export function makeSorcerer(kit, models) {
  const { root, nodes, meshes } = instance(kit, models.sorcerer, 'sorcerer', { cloneMaterials: true });
  const orb = meshes.find(m => m.name.startsWith('orb'));
  const eyes = meshes.filter(m => m.name.startsWith('seye')).map(m => m.material);
  const shield = kit.ball('shield', 5, root, 0, 2, 0, '#8E6BFF', { cast: false, seg: 24 });
  shield.material = kit.mat('#8E6BFF', 0.6, 0.25); shield.isPickable = false;
  return { root, body: pivot(nodes.sbody), staff: nodes.staff, orb, eyes, shield, j: rig(nodes, 'sorcerer', SORC_JOINTS) };
}

// s: { time, cast (0..1, 1 = just threw an orb), done (defeated), aware (hero in the hall) }
export function animateSorcerer(m, s) {
  const j = m.j, t = s.time;
  if (s.done) {
    // Slumped and powerless: head bowed, arms hanging, staff drooping.
    pose(j.sroot, 0); pose(j.sspine, 0.12); pose(j.schest, 0.08); pose(j.shead, 0.45);
    pose(j.sUpArmL, 0.2, 0, 0.05); pose(j.sForeArmL, 0.15); pose(j.sHandL, 0.3);
    pose(j.sUpArmR, 0.15, 0, -0.02); pose(j.sForeArmR, 0.2); pose(j.sHandR, -0.15);
    pose(j.shem0, -0.15); pose(j.shem1, -0.1);
    for (const e of m.eyes) e.emissiveIntensity = 0.15;
    return;
  }
  const c = s.cast, sway = Math.sin(t * 1.5);
  // Breathing, a slow menacing sway, the hood tilting to watch the hero.
  pose(j.sroot, 0, Math.sin(t * 0.7) * 0.05, sway * 0.03);
  pose(j.sspine, -0.04 - c * 0.15, -c * 0.25, 0);
  pose(j.schest, Math.sin(t * 2) * 0.03 - c * 0.1, -c * 0.15, 0);
  pose(j.shead, (s.aware ? 0.12 : -0.05) + Math.sin(t * 0.9) * 0.05, Math.sin(t * 0.5) * 0.15, Math.sin(t * 0.8) * 0.05);
  // The smoky hem trails and ripples as he hovers.
  pose(j.shem0, 0.06 + Math.sin(t * 1.5 + 0.5) * 0.05, 0, Math.sin(t * 1.1) * 0.05);
  pose(j.shem1, 0.08 + Math.sin(t * 1.5 + 1.2) * 0.09, Math.sin(t * 0.8) * 0.06, Math.sin(t * 1.3 + 1) * 0.08);
  // Left hand: claws the air while idle, thrusts forward when an orb flies.
  const reach = Math.max(c, s.aware ? 0.15 : 0);
  pose(j.sUpArmL, -0.2 - reach * 1.1 + Math.sin(t * 1.2) * 0.05, -reach * 0.3, -0.1 - reach * 0.25);
  pose(j.sForeArmL, -0.2 + reach * 0.3, 0, 0);
  pose(j.sHandL, -0.3 * reach + Math.sin(t * 3) * 0.1 * (1 - c), 0, 0);
  // Right hand raises the staff a little with each cast.
  pose(j.sUpArmR, -0.1 - c * 0.35 + Math.sin(t * 1.5 + 1) * 0.04, 0, 0.05);
  pose(j.sForeArmR, -0.1 - c * 0.3, 0, 0);
  pose(j.sHandR, 0, 0, 0);
  for (const e of m.eyes) e.emissiveIntensity = 1 + c * 1.5 + Math.sin(t * 4) * 0.2;
}

// Scenery props: a fresh copy of a tree or rock (geometry and textures are shared).
export function makeProp(kit, models, kind, x, z, scale = 1, ry = 0) {
  const { root, meshes } = instance(kit, models[kind], kind);
  root.position.set(x, 0, z); root.scaling.setAll(scale); root.rotation.y = ry;
  root.computeWorldMatrix(true);
  meshes.forEach(m => { m.computeWorldMatrix(true); m.freezeWorldMatrix(); });
  return { root, meshes, leaves: meshes.find(m => m.name.startsWith('leaves')), trunk: meshes.find(m => m.name.startsWith('trunk')) };
}
