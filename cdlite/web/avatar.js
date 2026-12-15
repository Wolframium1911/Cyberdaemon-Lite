// VRM avatar: relaxed rest pose, procedural breathing, sway, blink, gaze and lip sync.
// Ideas adapted from CyberDaemon's companionRender/petAnimator (small, new code).
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils } from "./vendor/three-vrm.module.min.js";

const clamp01 = (v) => Math.min(1, Math.max(0, Number(v) || 0));
const damp = (cur, target, lambda, dt) => THREE.MathUtils.damp(cur, target, lambda, dt);
const UPPER_ARM_Z = 1.22; // rad down from horizontal, as in CD's petAnimator rest pose
const ELBOW_BEND = 0.12; // rad of forward elbow bend, as in CD's petAnimator rest pose
const MOUTH_PRESETS = ["aa", "a", "ih", "ou", "ee", "oh"];
const VOWEL_VARIANTS = ["oh", "ih", "ee", "ou"];
const ORBIT_YAW_LIMIT = THREE.MathUtils.degToRad(70);
const ORBIT_PITCH_LIMIT = THREE.MathUtils.degToRad(20);
const FRAMED_PITCH = 0.07;
const HEAD_FOLLOW_YAW = THREE.MathUtils.degToRad(10);
const HEAD_FOLLOW_PITCH = THREE.MathUtils.degToRad(6);
const ORBIT_DAMP_PER_FRAME = 0.12;
const LIP_PEAK_DECAY_PER_FRAME = 0.995;
const REST_BONES = ["head", "chest", "spine", "leftUpperArm", "rightUpperArm", "leftLowerArm", "rightLowerArm"];
const AVATAR_STATES = ["idle", "listening", "hearing", "thinking", "speaking"];

function showStageError(message) {
  const el = document.getElementById("stageStatus");
  if (el) el.textContent = message;
}

class AvatarInstance {
  constructor(container) {
    this.container = container;
    this.vrm = null;
    this.renderer = null;
    this.scene = null;
    this.camera = null;
    this.rig = null;
    this.raf = 0;
    this.clock = new THREE.Clock();
    this.ro = null;
    this.rest = new Map();
    this.pose = new Map();
    this.bones = {};
    this.armSign = {};
    this.speaking = false;
    this.hasLevel = false;
    this.level = 0;
    this.mouth = 0;
    this.mouthTarget = 0;
    this.mouthPrimary = null;
    this.mouthSecondary = null;
    this.mouthUseSecondary = false;
    this.nextMouthAt = 0;
    this.nextBlinkAt = performance.now() + 2000 + Math.random() * 2000;
    this.blinkStart = -1;
    this.pointer = { x: 0, y: 0, clientX: 0, clientY: 0, active: false };
    this.gazeYaw = 0;
    this.gazePitch = 0;
    this.headYaw = 0;
    this.headPitch = 0;
    this.rigForwardSign = 1;
    this.lookTarget = null;
    this._desired = new THREE.Vector3();
    this._headPos = new THREE.Vector3();
    this._ray = new THREE.Vector3();
    this._camFwd = new THREE.Vector3();
    this._camRight = new THREE.Vector3();
    this._camUp = new THREE.Vector3();
    this._hit = new THREE.Vector3();
    this._off = new THREE.Vector3();
    this._tmp = new THREE.Vector3();
    this.viewTarget = new THREE.Vector3(0, 1.3, 0);
    this.viewSpan = 0.6;
    this.reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    this.lipPeak = 0.05;
    this.lastLoudAt = 0;
    this.currentVowel = null;
    this.nextVowelAt = 0;
    this.mouthVowels = [];
    this.visemes = null;
    this.hasVisemes = false;
    this.visemePresets = [];
    this.aaPreset = null;
    this.happy = 0;
    this.state = "idle";
    this.stateChangedAt = performance.now();
    this.stateYaw = 0;
    this.statePitch = 0;
    this.stateRoll = 0;
    this.stateLean = 0;
    this.stateLookX = 0;
    this.stateLookY = 0;
    this.stateBodyYaw = 0;
    this.idleGlance = { yaw: 0, pitch: 0, roll: 0, nextAt: performance.now() + 6000 + Math.random() * 6000, until: 0 };
    this.thinkSide = 1;
    this.thinkSwitched = false;
    this.hearingNodStart = -1;
    this.nextHearingNodAt = 0;
    this.hearingNodPitch = 0;
    this.relaxed = 0;
    this.speakEnergy = 0;
    this.idleTilt = { yaw: 0, pitch: 0, roll: 0, yawTarget: 0, pitchTarget: 0, rollTarget: 0, nextAt: performance.now() + 3500 };
    this.saccadeOffset = new THREE.Vector3();
    this.saccadeTarget = new THREE.Vector3();
    this.nextSaccadeAt = performance.now() + 1400;
    this.saccadeUntil = 0;
    this.weightShiftX = 0;
    this.weightShiftTarget = 0;
    this.nextWeightShiftAt = performance.now() + 7000;
    this.nodStart = -1;
    this.wasLoud = false;
    this.orbitCenter = new THREE.Vector3(0, 1.3, 0);
    this.framedDistance = 1.5;
    this.orbitYaw = 0;
    this.orbitPitch = FRAMED_PITCH;
    this.orbitScale = 1;
    this.orbitYawTarget = 0;
    this.orbitPitchTarget = FRAMED_PITCH;
    this.orbitScaleTarget = 1;
    this.draggingOrbit = false;
    this.orbitPointers = new Map();
    this.pinchDistance = 0;
    this._orbitAbort = null;
    this.onPointerMove = (event) => {
      if (this.draggingOrbit) return;
      // Raw client position: the gaze is measured against the avatar canvas
      // in updateLookTarget, not against the whole window.
      this.pointer.clientX = event.clientX;
      this.pointer.clientY = event.clientY;
      this.pointer.x = (event.clientX / Math.max(1, window.innerWidth)) * 2 - 1;
      this.pointer.y = (event.clientY / Math.max(1, window.innerHeight)) * 2 - 1;
      this.pointer.active = true;
    };
    this.onPointerLeave = () => { this.pointer.active = false; };
  }

  setSpeaking(value) {
    // Each sentence re-asserts speaking; only a real start resets the mouth,
    // or every sentence boundary would twitch it open for a frame.
    if (value && this.speaking) return;
    this.speaking = Boolean(value);
    if (this.speaking) {
      this.hasLevel = false;
      this.hasVisemes = false;
      this.visemes = null;
      // Give the audio-driven level a moment to arrive before any
      // text-only fallback flapping starts.
      this.nextMouthAt = performance.now() + 120;
      this.nextVowelAt = 0;
      this.currentVowel = null;
      this.lastLoudAt = performance.now();
      this.wasLoud = false;
    } else {
      this.hasLevel = false;
      this.hasVisemes = false;
      this.visemes = null;
      this.mouthTarget = 0;
      this.mouthUseSecondary = false;
      this.currentVowel = null;
      this.wasLoud = false;
    }
  }

  setState(state) {
    const next = AVATAR_STATES.includes(state) ? state : "idle";
    if (next === this.state) return;
    const now = performance.now();
    this.state = next;
    this.stateChangedAt = now;
    if (next === "thinking") {
      this.thinkSide = Math.random() < 0.5 ? -1 : 1;
      this.thinkSwitched = false;
    } else if (next === "hearing") {
      this.hearingNodStart = -1;
      this.nextHearingNodAt = now + 1500 + Math.random() * 1000;
    } else if (next === "idle") {
      this.idleGlance.yaw = 0;
      this.idleGlance.pitch = 0;
      this.idleGlance.roll = 0;
      this.idleGlance.until = 0;
      this.idleGlance.nextAt = now + 6000 + Math.random() * 6000;
    }
  }

  setLevel(value) {
    this.level = clamp01(value);
    this.hasLevel = true;
  }

  setVisemes(weights) {
    if (!weights || typeof weights !== "object") return;
    this.visemes = {
      aa: clamp01(weights.aa),
      ee: clamp01(weights.ee),
      ih: clamp01(weights.ih),
      oh: clamp01(weights.oh),
      ou: clamp01(weights.ou),
    };
    this.hasVisemes = true;
  }

  boneNode(name) {
    const humanoid = this.vrm && this.vrm.humanoid;
    if (!humanoid) return null;
    return humanoid.getNormalizedBoneNode(name) || humanoid.getRawBoneNode(name);
  }

  expr(name, value) {
    const manager = this.vrm && this.vrm.expressionManager;
    if (manager && manager.getExpression && manager.getExpression(name)) {
      manager.setValue(name, clamp01(value));
    }
  }

  applyBone(name, x, y, z) {
    const node = this.bones[name];
    const rest = this.rest.get(name);
    if (!node || !rest) return;
    node.quaternion.copy(rest);
    const pose = this.pose.get(name);
    if (pose) node.quaternion.multiply(pose);
    node.quaternion.multiply(new THREE.Quaternion().setFromEuler(new THREE.Euler(x, y, z)));
  }

  applyRestPose() {
    for (const [name, node] of Object.entries(this.bones)) {
      const rest = this.rest.get(name);
      if (!rest) continue;
      node.quaternion.copy(rest);
      const pose = this.pose.get(name);
      if (pose) node.quaternion.multiply(pose);
    }
  }

  // Normalized rig rotations are identity at load, so summing local positions
  // up the chain gives positions in rig space (before any scene turn).
  rigPosition(node) {
    const pos = new THREE.Vector3();
    for (let n = node; n; n = n.parent) pos.add(n.position);
    return pos;
  }

  // Relaxed rest pose measured from this model's own rig, so the signs come
  // out right for VRM 1.0 (rig faces +Z) and VRM 0.x (rig faces -Z, later
  // turned by VRMUtils.rotateVRM0) alike.
  setupRestPose() {
    this.pose.clear();
    this.armSign = {};
    const pos = (name) => { const n = this.boneNode(name); return n ? this.rigPosition(n) : null; };
    const hips = pos("hips"), head = pos("head");
    const up = hips && head ? head.clone().sub(hips) : new THREE.Vector3(0, 1, 0);
    if (up.lengthSq() > 1e-10) up.normalize(); else up.set(0, 1, 0);
    const lUpper = pos("leftUpperArm"), rUpper = pos("rightUpperArm");
    const forward = new THREE.Vector3(0, 0, -1);
    if (lUpper && rUpper) {
      forward.copy(lUpper).sub(rUpper).cross(up);
      if (forward.lengthSq() > 1e-10) forward.normalize(); else forward.set(0, 0, -1);
    }
    this.rigForwardSign = forward.z < 0 ? -1 : 1;
    const armPose = (side, upperName, lowerName, handName) => {
      const upper = pos(upperName), lower = pos(lowerName);
      if (!upper || !lower) return;
      const dir = lower.clone().sub(upper);
      if (dir.lengthSq() < 1e-10) return;
      dir.normalize();
      const sign = Math.abs(dir.x) > 0.01 ? -Math.sign(dir.x)
        : (side === "left" ? -this.rigForwardSign : this.rigForwardSign);
      this.armSign[side] = sign;
      const qUpper = new THREE.Quaternion().setFromEuler(new THREE.Euler(0, 0, sign * UPPER_ARM_Z));
      this.pose.set(upperName, qUpper);
      const hand = pos(handName);
      const foreDir = hand ? hand.clone().sub(lower) : dir.clone();
      if (foreDir.lengthSq() < 1e-10) foreDir.copy(dir); else foreDir.normalize();
      const after = foreDir.clone().applyQuaternion(qUpper);
      const axis = new THREE.Vector3().crossVectors(after, forward);
      if (axis.lengthSq() < 1e-10) return;
      axis.normalize();
      const flex = new THREE.Quaternion().setFromAxisAngle(axis, ELBOW_BEND);
      this.pose.set(lowerName, qUpper.clone().invert().multiply(flex).multiply(qUpper));
    };
    armPose("left", "leftUpperArm", "leftLowerArm", "leftHand");
    armPose("right", "rightUpperArm", "rightLowerArm", "rightHand");
  }

  probeMouth() {
    this.mouthPrimary = null;
    this.mouthSecondary = null;
    this.mouthUseSecondary = false;
    this.mouthVowels = [];
    this.visemePresets = [];
    this.aaPreset = null;
    this.currentVowel = null;
    const manager = this.vrm && this.vrm.expressionManager;
    if (!manager || !manager.getExpression) return;
    for (const name of MOUTH_PRESETS) {
      if (manager.getExpression(name)) { this.mouthPrimary = name; break; }
    }
    this.mouthVowels = VOWEL_VARIANTS.filter((name) => manager.getExpression(name));
    this.mouthSecondary = this.mouthVowels[0] || null;
    this.visemePresets = ["aa", "ee", "ih", "oh", "ou"].filter((name) => manager.getExpression(name));
    this.aaPreset = manager.getExpression("aa") ? "aa" : manager.getExpression("a") ? "a" : null;
  }

  applyMouth() {
    const manager = this.vrm && this.vrm.expressionManager;
    if (!manager || !this.mouthPrimary) return;
    for (const name of MOUTH_PRESETS) {
      if (manager.getExpression(name)) manager.setValue(name, 0);
    }
    if (this.speaking && this.hasVisemes && this.visemes && (this.visemePresets.length || this.aaPreset)) {
      for (const name of ["aa", "ee", "ih", "oh", "ou"]) {
        const preset = name === "aa" ? this.aaPreset
          : (this.visemePresets.includes(name) ? name : null);
        if (preset) manager.setValue(preset, clamp01(this.visemes[name]));
      }
      return;
    }
    const amount = clamp01(this.mouth);
    const extra = this.currentVowel && this.mouthVowels.includes(this.currentVowel) ? this.currentVowel : null;
    if (this.mouthPrimary === "aa") {
      manager.setValue("aa", amount * 0.8);
      if (extra && extra !== "aa") manager.setValue(extra, amount * 0.35);
    } else {
      manager.setValue(this.mouthPrimary, amount);
      if (extra && extra !== this.mouthPrimary) manager.setValue(extra, amount * 0.25);
    }
  }

  ensureRenderer() {
    if (this.renderer) return;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setClearColor(0x000000, 0);
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
    this.renderer.domElement.className = "vrm-canvas";
    this.container.append(this.renderer.domElement);
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.01, 100);
    const fill = new THREE.HemisphereLight(0xeef2ff, 0x64555d, 0.9);
    const key = new THREE.DirectionalLight(0xffffff, 2.2);
    key.position.set(0.6, 1.6, 2.5);
    const rimLight = new THREE.DirectionalLight(0xff3b26, 3.2);
    rimLight.name = "rimLight";
    rimLight.position.set(-1.6, 2.0, -2.2);
    this.scene.add(fill, key, rimLight);
    this.attachOrbitControls();
    this.rig = new THREE.Group();
    this.scene.add(this.rig);
    this.lookTarget = new THREE.Object3D();
    this.lookTarget.name = "avatarLookTarget";
    this.scene.add(this.lookTarget);
    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(this.container);
    window.addEventListener("pointermove", this.onPointerMove, { passive: true });
    document.addEventListener("mouseleave", this.onPointerLeave);
    this.resize();
  }

  attachOrbitControls() {
    const canvas = this.renderer && this.renderer.domElement;
    if (!canvas || this._orbitAbort) return;
    this._orbitAbort = new AbortController();
    const signal = this._orbitAbort.signal;
    canvas.addEventListener("pointerdown", (event) => this.onOrbitPointerDown(event), { signal });
    canvas.addEventListener("pointermove", (event) => this.onOrbitPointerMove(event), { signal });
    canvas.addEventListener("pointerup", (event) => this.onOrbitPointerEnd(event), { signal });
    canvas.addEventListener("pointercancel", (event) => this.onOrbitPointerEnd(event), { signal });
    canvas.addEventListener("wheel", (event) => this.onOrbitWheel(event), { signal, passive: false });
    canvas.addEventListener("dblclick", () => this.resetOrbitView(), { signal });
  }

  clampOrbitScale(value) {
    return Math.min(1.8, Math.max(0.6, value));
  }

  resetOrbitView() {
    this.orbitYawTarget = 0;
    this.orbitPitchTarget = FRAMED_PITCH;
    this.orbitScaleTarget = 1;
  }

  onOrbitPointerDown(event) {
    if (event.pointerType === "mouse" && event.button !== 0) return;
    this.orbitPointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    try { this.renderer.domElement.setPointerCapture(event.pointerId); } catch { /* capture is a nicety */ }
    this.draggingOrbit = true;
    this.renderer.domElement.classList.add("orbit-dragging");
    if (this.orbitPointers.size === 2) {
      const points = [...this.orbitPointers.values()];
      this.pinchDistance = Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y);
    }
    event.preventDefault();
  }

  onOrbitPointerMove(event) {
    if (!this.orbitPointers.has(event.pointerId)) return;
    const previous = this.orbitPointers.get(event.pointerId);
    const dx = event.clientX - previous.x;
    const dy = event.clientY - previous.y;
    this.orbitPointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (this.orbitPointers.size === 2) {
      const points = [...this.orbitPointers.values()];
      const distance = Math.hypot(points[0].x - points[1].x, points[0].y - points[1].y);
      if (this.pinchDistance > 0 && distance > 0) {
        this.orbitScaleTarget = this.clampOrbitScale(this.orbitScaleTarget * (this.pinchDistance / distance));
      }
      this.pinchDistance = distance;
      return;
    }
    if (this.orbitPointers.size === 1) {
      this.orbitYawTarget = THREE.MathUtils.clamp(this.orbitYawTarget - dx * 0.005, -ORBIT_YAW_LIMIT, ORBIT_YAW_LIMIT);
      this.orbitPitchTarget = THREE.MathUtils.clamp(this.orbitPitchTarget + dy * 0.005, -ORBIT_PITCH_LIMIT, ORBIT_PITCH_LIMIT);
    }
  }

  onOrbitPointerEnd(event) {
    this.orbitPointers.delete(event.pointerId);
    if (this.orbitPointers.size < 2) this.pinchDistance = 0;
    if (!this.orbitPointers.size) {
      this.draggingOrbit = false;
      if (this.renderer) this.renderer.domElement.classList.remove("orbit-dragging");
    }
  }

  onOrbitWheel(event) {
    event.preventDefault();
    const delta = event.deltaY * (event.deltaMode === 1 ? 16 : 1);
    this.orbitScaleTarget = this.clampOrbitScale(this.orbitScaleTarget * Math.exp(delta * 0.0012));
  }

  updateCamera(dt, snap = false) {
    if (!this.camera) return;
    if (snap) {
      this.orbitYaw = this.orbitYawTarget;
      this.orbitPitch = this.orbitPitchTarget;
      this.orbitScale = this.orbitScaleTarget;
    } else if (dt > 0) {
      const factor = 1 - Math.pow(1 - ORBIT_DAMP_PER_FRAME, dt * 60);
      this.orbitYaw += (this.orbitYawTarget - this.orbitYaw) * factor;
      this.orbitPitch += (this.orbitPitchTarget - this.orbitPitch) * factor;
      this.orbitScale += (this.orbitScaleTarget - this.orbitScale) * factor;
    }
    const distance = this.framedDistance * this.orbitScale;
    const cosPitch = Math.cos(this.orbitPitch);
    this.camera.position.set(
      this.orbitCenter.x + distance * Math.sin(this.orbitYaw) * cosPitch,
      this.orbitCenter.y + distance * Math.sin(this.orbitPitch),
      this.orbitCenter.z + distance * Math.cos(this.orbitYaw) * cosPitch,
    );
    this.camera.lookAt(this.viewTarget);
    this.camera.updateProjectionMatrix();
  }

  resize() {
    if (!this.renderer || !this.camera) return;
    const w = Math.max(1, this.container.clientWidth || 300);
    const h = Math.max(1, this.container.clientHeight || 300);
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.frameCamera();
  }

  frameCamera(resetOrbit = false) {
    if (!this.vrm || !this.camera) return;
    this.rig.rotation.set(0, 0, 0);
    this.rig.position.set(0, 0, 0);
    this.applyRestPose();
    try { this.vrm.update(0); } catch { /* keep measuring */ }
    this.vrm.scene.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(this.vrm.scene);
    const head = this.boneNode("head");
    const hips = this.boneNode("hips");
    if (!head) return;
    const headPos = head.getWorldPosition(new THREE.Vector3());
    const hipsPos = hips ? hips.getWorldPosition(new THREE.Vector3()) : null;
    let span = hipsPos ? headPos.y - hipsPos.y : 0;
    let hipsY = hipsPos ? hipsPos.y : 0;
    if (!(span > 0.05)) {
      const chest = this.boneNode("chest") || this.boneNode("spine");
      const baseY = chest ? chest.getWorldPosition(new THREE.Vector3()).y : headPos.y - 0.3;
      span = Math.max(0.1, (headPos.y - baseY) * 2.2);
      hipsY = headPos.y - span;
    }
    const fallbackHeadTopY = headPos.y + 0.22 * span;
    const headTopY = Number.isFinite(box.max.y) && box.max.y <= headPos.y + span
      ? Math.max(headPos.y + 0.22 * span, box.max.y) + 0.05 * span
      : fallbackHeadTopY;
    // Video-call framing: from mid-chest to a little above the head.
    const bottomY = hipsY + span * 0.45;
    const visibleHeight = (headTopY - bottomY) / 0.88;
    // The call controls float over the bottom of the stage on desktop
    // (--frame-bottom-inset in app.css); frame her in the strip above them
    // so the dock covers her chest, never her face.
    const insetPx = parseFloat(getComputedStyle(this.container).getPropertyValue("--frame-bottom-inset")) || 0;
    const canvasH = Math.max(1, this.container.clientHeight || 1);
    const clear = THREE.MathUtils.clamp(1 - insetPx / canvasH, 0.6, 1);
    const frameHeight = visibleHeight / clear;
    const centerY = bottomY + visibleHeight - frameHeight / 2;
    this.viewTarget.set(headPos.x, centerY, headPos.z);
    this.orbitCenter.set(headPos.x, centerY, headPos.z);
    this.viewSpan = visibleHeight;
    const halfTan = Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2));
    const aspect = Math.max(0.2, this.camera.aspect || 1);
    // Fit the height; only back off further when the frame is too narrow for the shoulders and arms.
    const neededWidth = visibleHeight * 0.7;
    this.framedDistance = Math.max((frameHeight / 2) / halfTan, (neededWidth / 2) / (halfTan * aspect));
    if (resetOrbit) this.resetOrbitView();
    this.updateCamera(0, true);
    if (this.lookTarget && !this.pointer.active) this.lookTarget.position.copy(this.camera.position);
  }

  disposeModel() {
    if (this.vrm) {
      this.vrm.scene.traverse((obj) => {
        if (obj.geometry) obj.geometry.dispose();
        const materials = Array.isArray(obj.material) ? obj.material : obj.material ? [obj.material] : [];
        for (const material of materials) {
          for (const key of Object.keys(material)) {
            const value = material[key];
            if (value && value.isTexture) value.dispose();
          }
          material.dispose();
        }
      });
      if (this.rig) this.rig.remove(this.vrm.scene);
      this.vrm = null;
    }
    this.bones = {};
    this.rest.clear();
    this.pose.clear();
    this.mouthPrimary = null;
    this.mouthSecondary = null;
    this.mouthUseSecondary = false;
    this.mouthVowels = [];
    this.visemePresets = [];
    this.aaPreset = null;
    this.visemes = null;
    this.hasVisemes = false;
    this.currentVowel = null;
    this.happy = 0;
  }

  async load(buffer) {
    this.disposeModel();
    try {
      this.ensureRenderer();
    } catch {
      throw new Error("3D avatars could not start in this browser. Keeping the CD face.");
    }
    const loader = new GLTFLoader().register((parser) => new VRMLoaderPlugin(parser));
    let gltf;
    try {
      gltf = await loader.parseAsync(buffer, "");
    } catch {
      this.unload();
      throw new Error("That avatar file could not be read. Keeping the CD face.");
    }
    const vrm = gltf.userData && gltf.userData.vrm;
    if (!vrm) {
      this.unload();
      throw new Error("That file is not a VRM avatar. Keeping the CD face.");
    }
    this.vrm = vrm;
    VRMUtils.rotateVRM0(vrm);
    this.rig.add(vrm.scene);
    this.rig.rotation.set(0, 0, 0);
    for (const name of REST_BONES) {
      const node = this.boneNode(name);
      if (node) { this.bones[name] = node; this.rest.set(name, node.quaternion.clone()); }
    }
    this.setupRestPose();
    this.applyRestPose();
    this.probeMouth();
    if (this.vrm.lookAt && this.lookTarget) this.vrm.lookAt.target = this.lookTarget;
    this.headYaw = 0;
    this.headPitch = 0;
    this.frameCamera(true);
    this.clock.start();
    cancelAnimationFrame(this.raf);
    const tick = () => {
      this.raf = requestAnimationFrame(tick);
      if (document.hidden) { this.clock.getDelta(); return; }
      this.step();
    };
    this.raf = requestAnimationFrame(tick);
  }

  updateLookTarget(dt) {
    if (!this.lookTarget || !this.camera) return;
    const desired = this._desired;
    this.gazeYaw = 0;
    this.gazePitch = 0;
    if (this.pointer.active && this.vrm && !this.draggingOrbit && this.renderer) {
      this.camera.updateMatrixWorld(true);
      const head = this.boneNode("head");
      const headPos = head ? head.getWorldPosition(this._headPos) : this._headPos.copy(this.viewTarget);
      // Cursor in the canvas's own coordinates (the canvas is only part of
      // the window; measuring against the window aimed the gaze off-face).
      const rect = this.renderer.domElement.getBoundingClientRect();
      const nx = rect.width > 0 ? ((this.pointer.clientX - rect.left) / rect.width) * 2 - 1 : 0;
      const ny = rect.height > 0 ? -(((this.pointer.clientY - rect.top) / rect.height) * 2 - 1) : 0;
      const camPos = this.camera.position;
      const fwd = this.camera.getWorldDirection(this._camFwd);
      const dir = this._ray.set(nx, ny, 0.5).unproject(this.camera).sub(camPos).normalize();
      const depth = this._tmp.copy(headPos).sub(camPos).dot(fwd);
      const denom = dir.dot(fwd);
      if (depth > 1e-3 && denom > 1e-4) {
        // Where the cursor sits on the plane of her face...
        const hit = this._hit.copy(camPos).addScaledVector(dir, depth / denom);
        const off = this._off.copy(hit).sub(headPos);
        const maxOff = Math.max(0.5, this.viewSpan * 1.5);
        if (off.length() > maxOff) off.setLength(maxOff);
        const right = this._camRight.setFromMatrixColumn(this.camera.matrixWorld, 0);
        const up = this._camUp.setFromMatrixColumn(this.camera.matrixWorld, 1);
        this.gazeYaw = Math.atan2(off.dot(right), depth);
        this.gazePitch = Math.atan2(off.dot(up), depth);
        // ...carried out to the viewer's depth. The old target stayed on her
        // face plane, beside or behind her own eyes, so the gaze clamped
        // (mostly downwards). Now she looks out of the screen at the cursor.
        desired.copy(headPos).add(off).addScaledVector(fwd, -depth);
      } else {
        desired.copy(camPos);
      }
    } else {
      desired.copy(this.camera.position).add(this.saccadeOffset);
      desired.x += this.stateLookX * this.viewSpan;
      desired.y += this.stateLookY * this.viewSpan;
    }
    const p = this.lookTarget.position;
    p.x = damp(p.x, desired.x, 8, dt);
    p.y = damp(p.y, desired.y, 8, dt);
    p.z = damp(p.z, desired.z, 8, dt);
  }

  step() {
    if (!this.vrm || !this.renderer || document.hidden) return;
    const dt = Math.min(0.12, this.clock.getDelta());
    const t = this.clock.elapsedTime;
    const amp = this.reduced ? 0.25 : 1;
    const breath = (Math.sin(t * 1.65) * 0.02 + Math.sin(t * 0.69 + 0.8) * 0.007) * amp;
    const now = performance.now();
    if (now >= this.nextBlinkAt) {
      this.blinkStart = now;
      const blinkGap = 2000 + Math.random() * 4000;
      this.nextBlinkAt = now + blinkGap * (this.state === "thinking" ? 1.6 : 1);
    }
    let blink = 0;
    if (this.blinkStart >= 0) {
      const age = now - this.blinkStart;
      if (age < 180) blink = Math.sin((age / 180) * Math.PI) ** 2;
      else this.blinkStart = -1;
    }
    this.expr("blink", blink);
    if (now >= this.idleTilt.nextAt) {
      this.idleTilt.yawTarget = (Math.random() - 0.5) * 0.06;
      this.idleTilt.pitchTarget = (Math.random() - 0.5) * 0.03;
      this.idleTilt.rollTarget = (Math.random() - 0.5) * 0.05;
      this.idleTilt.nextAt = now + 4000 + Math.random() * 3000;
    }
    this.idleTilt.yaw = damp(this.idleTilt.yaw, this.idleTilt.yawTarget, 1.8, dt);
    this.idleTilt.pitch = damp(this.idleTilt.pitch, this.idleTilt.pitchTarget, 1.8, dt);
    this.idleTilt.roll = damp(this.idleTilt.roll, this.idleTilt.rollTarget, 1.8, dt);
    const saccadeScale = (this.state === "listening" || this.state === "hearing" || this.state === "speaking") ? 0.35
      : this.state === "thinking" ? 0.4 : 1;
    if (now >= this.nextSaccadeAt) {
      const spanScale = Math.max(0.2, this.viewSpan);
      this.saccadeTarget.set((Math.random() - 0.5) * 0.16 * spanScale * saccadeScale, (Math.random() - 0.5) * 0.08 * spanScale * saccadeScale, 0);
      this.saccadeUntil = now + 180 + Math.random() * 120;
      this.nextSaccadeAt = now + 1000 + Math.random() * 2000;
    }
    if (now >= this.saccadeUntil) this.saccadeTarget.set(0, 0, 0);
    this.saccadeOffset.x = damp(this.saccadeOffset.x, this.saccadeTarget.x * amp, 18, dt);
    this.saccadeOffset.y = damp(this.saccadeOffset.y, this.saccadeTarget.y * amp, 18, dt);
    if (now >= this.nextWeightShiftAt) {
      this.weightShiftTarget = (Math.random() - 0.5) * 0.04 * Math.max(0.2, this.viewSpan);
      this.nextWeightShiftAt = now + 6000 + Math.random() * 4000;
    }
    this.weightShiftX = damp(this.weightShiftX, this.weightShiftTarget, 1.5, dt);
    // Per-state pose targets, damped below so states blend over about 0.4 s.
    this.speakEnergy = damp(this.speakEnergy, this.state === "speaking" ? (this.hasLevel ? this.level : this.mouth) : 0, 8, dt);
    let stYaw = 0, stPitch = 0, stRoll = 0, stLean = 0, stLookX = 0, stLookY = 0;
    const stBodyTarget = Math.sin(t * 0.27) * 0.03 + Math.sin(t * 0.11 + 1.3) * 0.018;
    let stBody = stBodyTarget;
    let armGestureL = 0, armGestureR = 0, chestYawExtra = 0;
    if (this.state === "idle") {
      const glance = this.idleGlance;
      if (now >= glance.nextAt) {
        if (Math.random() < 0.65) {
          glance.yaw = (0.08 + Math.random() * (0.18 - 0.08)) * (Math.random() < 0.5 ? -1 : 1);
          glance.pitch = (Math.random() - 0.5) * 0.03;
        } else {
          glance.yaw = (Math.random() - 0.5) * 0.06;
          glance.pitch = 0.04 + Math.random() * (0.06 - 0.04);
        }
        glance.roll = Math.random() < 0.4 ? (Math.random() - 0.5) * 0.08 : 0;
        glance.until = now + 1500 + Math.random() * 1500;
        glance.nextAt = now + 6000 + Math.random() * 6000;
      }
      if (glance.until && now >= glance.until) { glance.yaw = 0; glance.pitch = 0; glance.roll = 0; glance.until = 0; }
      stYaw = glance.yaw;
      stPitch = glance.pitch;
      stRoll = glance.roll;
      stLookX = THREE.MathUtils.clamp(glance.yaw * 1.1, -0.2, 0.2);
      stLookY = THREE.MathUtils.clamp(-glance.pitch * 1.2, -0.1, 0.1);
      stBody = Math.sin(t * 0.21) * 0.08;
    } else if (this.state === "listening") {
      stRoll = 0.06;
      stLean = 0.05;
    } else if (this.state === "hearing") {
      stRoll = 0.05;
      stLean = 0.05;
      if (now >= this.nextHearingNodAt) {
        this.hearingNodStart = now;
        this.nextHearingNodAt = now + 1500 + Math.random() * 1000;
      }
    } else if (this.state === "thinking") {
      if (!this.thinkSwitched && now - this.stateChangedAt > 2500) {
        this.thinkSide *= -1;
        this.thinkSwitched = true;
      }
      stYaw = 0.12 * this.thinkSide + Math.sin(t * 0.6) * 0.015;
      stPitch = -0.07 + Math.sin(t * 0.43) * 0.01;
      stRoll = 0.03 * this.thinkSide;
      stLean = 0.01;
      stLookX = 0.2 * this.thinkSide;
      stLookY = 0.25;
    } else if (this.state === "speaking") {
      const energy = this.speakEnergy;
      stYaw = Math.sin(t * 1.7) * 0.02 + Math.sin(t * 0.83 + 1) * (0.015 + 0.03 * energy);
      stPitch = Math.sin(t * 1.3) * 0.012 + Math.sin(t * 0.71) * (0.01 + 0.02 * energy);
      stRoll = Math.sin(t * 0.9 + 0.5) * 0.02;
      stLean = 0.02;
      armGestureL = THREE.MathUtils.clamp(Math.sin(t * 1.4 + 0.7) * (0.025 + 0.05 * energy), -0.08, 0.08);
      armGestureR = THREE.MathUtils.clamp(Math.sin(t * 1.15 + 2.1) * (0.02 + 0.045 * energy), -0.08, 0.08);
      chestYawExtra = Math.sin(t * 0.9) * (0.01 + 0.025 * energy);
    }
    this.hearingNodPitch = 0;
    if (this.hearingNodStart >= 0) {
      const hearingNodAge = now - this.hearingNodStart;
      if (hearingNodAge < 420) this.hearingNodPitch = Math.sin((hearingNodAge / 420) * Math.PI) * 0.022 * amp;
      else this.hearingNodStart = -1;
    }
    this.stateYaw = damp(this.stateYaw, stYaw * amp, 5.5, dt);
    this.statePitch = damp(this.statePitch, stPitch * amp, 5.5, dt);
    this.stateRoll = damp(this.stateRoll, stRoll * amp, 5.5, dt);
    this.stateLean = damp(this.stateLean, stLean * amp, 5.5, dt);
    this.stateLookX = damp(this.stateLookX, stLookX * amp, 5.5, dt);
    this.stateLookY = damp(this.stateLookY, stLookY * amp, 5.5, dt);
    this.stateBodyYaw = damp(this.stateBodyYaw, stBody, 2.5, dt);
    this.relaxed = damp(this.relaxed, this.state === "hearing" ? 0.35 : 0, 5.5, dt);
    this.expr("relaxed", this.relaxed);
    const pointerBlocked = this.draggingOrbit || this.orbitPointers.size > 0;
    this.updateLookTarget(dt);
    // The head follows the same angles as the eyes, a fraction of the way:
    // cursor to the right turns it right (+yaw), above her lifts it (-pitch).
    const pointerOn = !pointerBlocked && this.pointer.active;
    const yawGoal = pointerOn ? THREE.MathUtils.clamp(this.gazeYaw * 0.4, -HEAD_FOLLOW_YAW, HEAD_FOLLOW_YAW) : 0;
    const pitchGoal = pointerOn ? THREE.MathUtils.clamp(-this.gazePitch * 0.4, -HEAD_FOLLOW_PITCH, HEAD_FOLLOW_PITCH) : 0;
    this.headYaw = damp(this.headYaw, yawGoal, 6, dt);
    this.headPitch = damp(this.headPitch, pitchGoal, 6, dt);
    let opennessTarget = 0;
    const useVisemes = this.speaking && this.hasVisemes && this.visemes
      && (this.visemePresets.length > 0 || this.aaPreset);
    if (this.speaking) {
      if (useVisemes) {
        opennessTarget = clamp01(this.visemes.aa + this.visemes.ee + this.visemes.ih + this.visemes.oh + this.visemes.ou);
        if (opennessTarget >= 0.04) { this.lastLoudAt = now; this.wasLoud = true; }
      } else if (this.hasLevel) {
        this.lipPeak = Math.max(0.05, Math.max(this.level, this.lipPeak * Math.pow(LIP_PEAK_DECAY_PER_FRAME, dt * 60)));
        opennessTarget = clamp01(this.level / this.lipPeak) * 0.95;
        this.mouthUseSecondary = false;
        if (opennessTarget >= 0.04) { this.lastLoudAt = now; this.wasLoud = true; }
      } else if (now >= this.nextMouthAt) {
        opennessTarget = Math.random() < 0.18 ? 0 : 0.15 + Math.random() * 0.7;
        this.nextMouthAt = now + 90 + Math.random() * 190;
        if (opennessTarget > 0.05) { this.lastLoudAt = now; this.wasLoud = true; }
      }
      if (!useVisemes && this.mouth > 0.05 && now >= this.nextVowelAt && this.mouthVowels.length) {
        this.currentVowel = this.mouthVowels[Math.floor(Math.random() * this.mouthVowels.length)];
        this.nextVowelAt = now + 80 + Math.random() * 80;
      }
      if (this.wasLoud && opennessTarget < 0.04 && now - this.lastLoudAt >= 120) {
        this.nodStart = now;
        this.wasLoud = false;
      }
    } else {
      this.wasLoud = false;
    }
    this.mouthTarget = opennessTarget;
    const mouthLambda = opennessTarget > this.mouth ? 28 : 14;
    this.mouth = damp(this.mouth, this.mouthTarget, mouthLambda, dt);
    if (opennessTarget < 0.04 && now - this.lastLoudAt >= 120) {
      this.mouth = 0;
      if (useVisemes) this.visemes = { aa: 0, ee: 0, ih: 0, oh: 0, ou: 0 };
    }
    this.applyMouth();
    this.happy = damp(this.happy, this.speaking ? 0.25 : 0, 6, dt);
    this.expr("happy", this.happy);
    let nodPitch = 0;
    if (this.nodStart >= 0) {
      const nodAge = now - this.nodStart;
      if (nodAge < 380) nodPitch = Math.sin((nodAge / 380) * Math.PI) * 0.035 * amp;
      else this.nodStart = -1;
    }
    const pitchSign = this.rigForwardSign;
    const chestName = this.bones.chest ? "chest" : "spine";
    const pointerWins = !pointerBlocked && this.pointer.active;
    const idleScale = this.state === "idle" ? 1 : 0.35;
    this.applyBone(chestName, pitchSign * (breath + this.stateLean), Math.sin(t * 0.47) * 0.01 * amp + chestYawExtra * amp, 0);
    this.applyBone("head", pitchSign * (breath * 0.45 + this.headPitch + this.idleTilt.pitch * amp * idleScale + nodPitch + this.hearingNodPitch + (pointerWins ? 0 : this.statePitch)),
      this.headYaw + this.idleTilt.yaw * amp * idleScale + Math.sin(t * 0.27) * 0.02 * amp + (pointerWins ? 0 : this.stateYaw),
      this.idleTilt.roll * amp * idleScale + Math.sin(t * 0.11 + 1.3) * 0.012 * amp + this.stateRoll);
    const armSway = breath * 0.5;
    this.applyBone("leftUpperArm", armSway + armGestureL * amp, 0, (this.armSign.left || 1) * armSway);
    this.applyBone("rightUpperArm", armSway + armGestureR * amp, 0, (this.armSign.right || -1) * armSway);
    this.applyBone("leftLowerArm", armSway * 0.6 - armGestureL * 0.6 * amp, 0, 0);
    this.applyBone("rightLowerArm", armSway * 0.6 - armGestureR * 0.6 * amp, 0, 0);
    this.rig.rotation.y = this.stateBodyYaw * amp;
    this.rig.rotation.z = this.weightShiftX * 0.8 * amp;
    this.rig.position.x = this.weightShiftX * amp;
    this.rig.position.y = Math.sin(t * 1.65) * 0.004 * amp * Math.max(0.2, this.viewSpan);
    this.updateCamera(dt);
    try { this.vrm.update(dt); } catch { /* keep rendering */ }
    this.renderer.render(this.scene, this.camera);
  }

  unload() {
    cancelAnimationFrame(this.raf);
    this.raf = 0;
    if (this.ro) { this.ro.disconnect(); this.ro = null; }
    if (this._orbitAbort) { this._orbitAbort.abort(); this._orbitAbort = null; }
    this.orbitPointers.clear();
    this.draggingOrbit = false;
    this.pinchDistance = 0;
    window.removeEventListener("pointermove", this.onPointerMove);
    document.removeEventListener("mouseleave", this.onPointerLeave);
    this.disposeModel();
    this.lookTarget = null;
    if (this.renderer) {
      this.renderer.dispose();
      if (this.renderer.domElement.parentNode) this.renderer.domElement.remove();
      this.renderer = null;
    }
    this.scene = null;
    this.camera = null;
    this.rig = null;
    this.speaking = false;
    this.hasLevel = false;
    this.hasVisemes = false;
    this.visemes = null;
    this.mouth = 0;
    this.mouthTarget = 0;
    this.headYaw = 0;
    this.headPitch = 0;
    this.happy = 0;
    this.nodStart = -1;
    this.currentVowel = null;
    this.state = "idle";
    this.stateChangedAt = performance.now();
    this.stateYaw = 0;
    this.statePitch = 0;
    this.stateRoll = 0;
    this.stateLean = 0;
    this.stateLookX = 0;
    this.stateLookY = 0;
    this.stateBodyYaw = 0;
    this.hearingNodStart = -1;
    this.nextHearingNodAt = 0;
    this.hearingNodPitch = 0;
    this.relaxed = 0;
    this.speakEnergy = 0;
  }
}

export function createAvatar(container) {
  const instance = new AvatarInstance(container);
  return {
    container,
    loadVrm: (buffer) => instance.load(buffer),
    unloadVrm: () => instance.unload(),
    dispose: () => instance.unload(),
    setSpeaking: (value) => instance.setSpeaking(value),
    setState: (state) => instance.setState(state),
    setLevel: (value) => instance.setLevel(value),
    setVisemes: (weights) => instance.setVisemes(weights),
    get loaded() { return Boolean(instance.vrm); },
  };
}

let primary = null;

export async function loadVrm(arrayBuffer, container) {
  const target = container || document.getElementById("stage");
  if (!target) throw new Error("No place to show the avatar. Keeping the CD face.");
  if (primary && primary.container !== target) { primary.unloadVrm(); primary = null; }
  if (!primary) primary = createAvatar(target);
  try {
    await primary.loadVrm(arrayBuffer);
  } catch (err) {
    primary.unloadVrm();
    primary = null;
    showStageError(err.message || "That avatar could not be loaded. Keeping the CD face.");
    throw err;
  }
  return primary;
}

export function unloadVrm() {
  if (primary) primary.unloadVrm();
  primary = null;
}

export function setSpeaking(speaking) {
  if (primary) primary.setSpeaking(speaking);
}

export function setState(state) {
  if (primary) primary.setState(state);
}

export function setLevel(level) {
  if (primary) primary.setLevel(level);
}

export function setVisemes(visemes) {
  if (primary) primary.setVisemes(visemes);
}
