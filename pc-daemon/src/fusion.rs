//! Fusao IMU (Switch/Joy-Con) + visao (MediaPipe) -> poses de trackers para o SteamVR/VMT.

use serde::Deserialize;

use crate::filters::{Ahrs, OneEuroVec3, Quat, Vec3};
use crate::protocol::{ImuData, SwitchVrPacket};

pub const OCCLUSION_TIMEOUT_S: f32 = 0.3;
/// Salto maximo aceito entre frames de visao (spec: 0.25 m).
pub const MAX_VISION_JUMP_M: f32 = 0.25;
pub const VELOCITY_MAX_MPS: f32 = 4.0;

#[derive(Debug, Clone, Deserialize, Default)]
pub struct HandVis {
    #[serde(default)]
    pub detected: bool,
    #[serde(default)]
    pub confidence: f32,
    #[serde(default)]
    pub wrist: Option<[f32; 3]>,
    #[serde(default)]
    pub curl: [f32; 5],
}

#[derive(Debug, Clone, Deserialize, Default)]
pub struct BodyVis {
    #[serde(default)]
    pub left_shoulder: Option<[f32; 3]>,
    #[serde(default)]
    pub right_shoulder: Option<[f32; 3]>,
    #[serde(default)]
    pub left_elbow: Option<[f32; 3]>,
    #[serde(default)]
    pub right_elbow: Option<[f32; 3]>,
    #[serde(default)]
    pub left_wrist: Option<[f32; 3]>,
    #[serde(default)]
    pub right_wrist: Option<[f32; 3]>,
    #[serde(default)]
    pub left_hip: Option<[f32; 3]>,
    #[serde(default)]
    pub right_hip: Option<[f32; 3]>,
    #[serde(default)]
    pub left_knee: Option<[f32; 3]>,
    #[serde(default)]
    pub right_knee: Option<[f32; 3]>,
    #[serde(default)]
    pub left_ankle: Option<[f32; 3]>,
    #[serde(default)]
    pub right_ankle: Option<[f32; 3]>,
}

#[derive(Debug, Clone, Deserialize, Default)]
pub struct VisionFrame {
    #[serde(default)]
    pub ts_us: u64,
    #[serde(default)]
    pub frame_id: u64,
    #[serde(default)]
    pub head_pos: Option<[f32; 3]>,
    #[serde(default)]
    pub body: BodyVis,
    #[serde(default)]
    pub left_hand: Option<HandVis>,
    #[serde(default)]
    pub right_hand: Option<HandVis>,
}

#[derive(Copy, Clone, Debug)]
pub struct Calibration {
    pub eye_height: f32,
    pub arm_length: f32,
    pub shoulder_width: f32,
}

impl Default for Calibration {
    fn default() -> Self {
        Self { eye_height: 1.6, arm_length: 0.65, shoulder_width: 0.38 }
    }
}

#[derive(Copy, Clone, Debug)]
pub struct Tracker {
    pub pos: Vec3,
    pub quat: Quat, // orientacao no mundo
}

impl Tracker {
    pub fn quat_xyzw(&self) -> [f32; 4] {
        self.quat.to_xyzw()
    }
    pub fn pos_array(&self) -> [f32; 3] {
        self.pos.0
    }
}

#[derive(Copy, Clone, Debug)]
pub struct FusionOutput {
    pub hmd: Tracker,
    pub left_ctrl: Tracker,
    pub right_ctrl: Tracker,
    pub hip: Tracker,
    pub left_foot: Tracker,
    pub right_foot: Tracker,
    pub curls: [[f32; 5]; 2], // [esq, dir] 0 aberto .. 1 fechado
    pub left_occluded: bool,
    pub right_occluded: bool,
}

struct HandState {
    pos: Vec3,
    raw_last: Option<Vec3>,
    filter: OneEuroVec3,
    curl: [f32; 5],
    last_seen_s: Option<f32>,
    initialized: bool,
}

impl HandState {
    fn new() -> Self {
        Self {
            pos: Vec3([0.0; 3]),
            raw_last: None,
            filter: OneEuroVec3::new(1.8, 0.08),
            curl: [0.0; 5],
            last_seen_s: None,
            initialized: false,
        }
    }
}

pub struct FusionEngine {
    pub calib: Calibration,
    ahrs_hmd: Ahrs,
    ahrs_left: Ahrs,
    ahrs_right: Ahrs,
    filter_hmd_pos: OneEuroVec3,
    filter_body: [OneEuroVec3; 3], // hip, foot_l, foot_r
    hand_left: HandState,
    hand_right: HandState,
    hmd_pos: Vec3,
    body_pos: [Vec3; 3],
    body_seen_s: Option<f32>,
    last_vision_frame: Option<u64>,
    initialized: bool,
}

impl FusionEngine {
    pub fn new(calib: Calibration) -> Self {
        Self {
            calib,
            ahrs_hmd: Ahrs::new(0.5),
            ahrs_left: Ahrs::new(0.5),
            ahrs_right: Ahrs::new(0.5),
            filter_hmd_pos: OneEuroVec3::new(1.2, 0.04),
            filter_body: [
                OneEuroVec3::new(1.2, 0.04),
                OneEuroVec3::new(1.2, 0.04),
                OneEuroVec3::new(1.2, 0.04),
            ],
            hand_left: HandState::new(),
            hand_right: HandState::new(),
            hmd_pos: Vec3([0.0, 1.6, 0.0]),
            body_pos: [
                Vec3([0.0, 0.95, 0.0]),
                Vec3([-0.12, 0.05, 0.0]),
                Vec3([0.12, 0.05, 0.0]),
            ],
            body_seen_s: None,
            last_vision_frame: None,
            initialized: false,
        }
    }

    /// Atualiza os AHRS com um pacote dos IMUs. Chamar a cada pacote novo do Switch.
    pub fn update_switch_imu(&mut self, pkt: &SwitchVrPacket, dt: f32) {
        // Copia antes de emprestar: campos de struct packed nao podem ser referenciados.
        let hmd = pkt.hmd;
        let left = pkt.left_imu;
        let right = pkt.right_imu;
        self.ahrs_hmd.update(imu_acc(&hmd), imu_gyro(&hmd), dt);
        self.ahrs_left.update(imu_acc(&left), imu_gyro(&left), dt);
        self.ahrs_right.update(imu_acc(&right), imu_gyro(&right), dt);
    }

    /// Atualiza a fusao com a ultima visao disponivel. `now_s`: relogio local em segundos.
    /// `vision_age_s`: idade do ultimo frame de visao recebido (para o timeout de oclusao).
    pub fn update_vision(&mut self, vision: &VisionFrame, now_s: f32, dt_s: f32) {
        if !self.initialized {
            self.initialized = true;
            self.hand_left.pos = self.rest_pos(&vision.body, true);
            self.hand_right.pos = self.rest_pos(&vision.body, false);
            self.hmd_pos = Vec3([0.0, self.calib.eye_height, 0.0]);
            self.hand_left.last_seen_s = None;
            self.hand_right.last_seen_s = None;
        }

        // Cabeca: posicao da visao (se houver), suavizada; senao mantem.
        if let Some(hp) = vision.head_pos {
            self.hmd_pos = self.filter_hmd_pos.filter(Vec3(hp), now_s);
        }

        // Corpo (quadril/pes) a partir dos world landmarks.
        let body = &vision.body;
        let hip = midpoint(opt_vec(body.left_hip), opt_vec(body.right_hip));
        let fl = opt_vec(body.left_ankle);
        let fr = opt_vec(body.right_ankle);
        if let Some(h) = hip {
            self.body_pos[0] = self.filter_body[0].filter(h, now_s);
        } else if let (Some(a), Some(b)) = (fl, fr) {
            self.body_pos[0] = self.filter_body[0].filter(midpoint(Some(a), Some(b)).unwrap().add(Vec3([0.0, 0.9, 0.0])), now_s);
        }
        if let Some(v) = fl {
            self.body_pos[1] = self.filter_body[1].filter(v, now_s);
            self.body_seen_s = Some(now_s);
        }
        if let Some(v) = fr {
            self.body_pos[2] = self.filter_body[2].filter(v, now_s);
            self.body_seen_s = Some(now_s);
        }

        // Maos.
        let new_frame = self.last_vision_frame != Some(vision.frame_id);
        if new_frame {
            self.last_vision_frame = Some(vision.frame_id);
        }
        let hmd_pos = self.hmd_pos;
        let calib = self.calib;
        if !self.hand_left.initialized {
            self.hand_left.pos = rest_pos_for(&vision.body, true, &hmd_pos, &calib);
        }
        if !self.hand_right.initialized {
            self.hand_right.pos = rest_pos_for(&vision.body, false, &hmd_pos, &calib);
        }
        update_hand(
            &mut self.hand_left,
            vision.left_hand.as_ref(),
            &vision.body,
            true,
            now_s,
            dt_s,
            new_frame,
            &hmd_pos,
            &calib,
        );
        update_hand(
            &mut self.hand_right,
            vision.right_hand.as_ref(),
            &vision.body,
            false,
            now_s,
            dt_s,
            new_frame,
            &hmd_pos,
            &calib,
        );
    }

    fn rest_pos(&self, body: &BodyVis, is_left: bool) -> Vec3 {
        rest_pos_for(body, is_left, &self.hmd_pos, &self.calib)
    }

    fn occluded(&self, st: &HandState, now_s: f32) -> bool {
        st.last_seen_s
            .map(|t| (now_s - t) > OCCLUSION_TIMEOUT_S)
            .unwrap_or(true)
    }

    pub fn output(&self, now_s: f32) -> FusionOutput {
        let qh = self.ahrs_hmd.q;
        let ql = self.ahrs_left.q;
        let qr = self.ahrs_right.q;
        FusionOutput {
            hmd: Tracker { pos: self.hmd_pos, quat: qh },
            left_ctrl: Tracker { pos: self.hand_left.pos, quat: ql },
            right_ctrl: Tracker { pos: self.hand_right.pos, quat: qr },
            hip: Tracker { pos: self.body_pos[0], quat: Quat::identity() },
            left_foot: Tracker { pos: self.body_pos[1], quat: Quat::identity() },
            right_foot: Tracker { pos: self.body_pos[2], quat: Quat::identity() },
            curls: [self.hand_left.curl, self.hand_right.curl],
            left_occluded: self.occluded(&self.hand_left, now_s),
            right_occluded: self.occluded(&self.hand_right, now_s),
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn update_hand(
    st: &mut HandState,
    hand: Option<&HandVis>,
    body: &BodyVis,
    is_left: bool,
    now_s: f32,
    dt_s: f32,
    new_frame: bool,
    hmd_pos: &Vec3,
    calib: &Calibration,
) {
    let mut accepted = false;
    if new_frame {
        if let Some(h) = hand {
            if h.detected {
                if let Some(w) = h.wrist {
                    let w = Vec3(w);
                    let jump_ok = match st.raw_last {
                        None => true,
                        Some(prev) => {
                            let d = w.sub(prev).len();
                            d <= MAX_VISION_JUMP_M.max(VELOCITY_MAX_MPS * dt_s.max(0.016))
                        }
                    };
                    if jump_ok {
                        // Trava de comprimento de braco: projeta na esfera do ombro.
                        let shoulder = shoulder_for(body, is_left, hmd_pos, calib.shoulder_width);
                        let clamped = clamp_arm_length(shoulder, w, calib.arm_length);
                        let filtered = st.filter.filter(clamped, now_s);
                        st.pos = filtered;
                        st.initialized = true;
                        st.raw_last = Some(w);
                        st.last_seen_s = Some(now_s);
                        accepted = true;
                    }
                }
            }
        }
    }
    if !accepted {
        // Sem atualizacao aceita: se passou do timeout, lerp para pose de descanso.
        let timed_out = st
            .last_seen_s
            .map(|t| (now_s - t) > OCCLUSION_TIMEOUT_S)
            .unwrap_or(true);
        if timed_out {
            let rest = rest_pos_for(body, is_left, hmd_pos, calib);
            let k = 1.0 - (-dt_s.max(0.0) / 0.15).exp();
            st.pos = Vec3([
                st.pos.0[0] + (rest.0[0] - st.pos.0[0]) * k,
                st.pos.0[1] + (rest.0[1] - st.pos.0[1]) * k,
                st.pos.0[2] + (rest.0[2] - st.pos.0[2]) * k,
            ]);
        }
    }
    if let Some(h) = hand {
        for i in 0..5 {
            let c = h.curl[i].clamp(0.0, 1.0);
            st.curl[i] += (c - st.curl[i]) * 0.35;
        }
    }
}

fn rest_pos_for(body: &BodyVis, is_left: bool, hmd_pos: &Vec3, calib: &Calibration) -> Vec3 {
    let sh = shoulder_for(body, is_left, hmd_pos, calib.shoulder_width);
    let side = if is_left { -1.0 } else { 1.0 };
    sh.add(Vec3([side * 0.05, -0.28, -0.22]))
}

fn imu_acc(imu: &ImuData) -> Vec3 {
    let a = imu.acc;
    Vec3(a)
}

fn imu_gyro(imu: &ImuData) -> Vec3 {
    let g = imu.gyro;
    Vec3(g)
}

fn opt_vec(v: Option<[f32; 3]>) -> Option<Vec3> {
    v.map(Vec3)
}

fn midpoint(a: Option<Vec3>, b: Option<Vec3>) -> Option<Vec3> {
    match (a, b) {
        (Some(a), Some(b)) => Some(a.add(b).scale(0.5)),
        (Some(a), None) => Some(a),
        (None, Some(b)) => Some(b),
        _ => None,
    }
}

fn shoulder_for(body: &BodyVis, is_left: bool, hmd_pos: &Vec3, shoulder_width: f32) -> Vec3 {
    let v = if is_left { body.left_shoulder } else { body.right_shoulder };
    if let Some(s) = v {
        return Vec3(s);
    }
    let side = if is_left { -1.0 } else { 1.0 };
    hmd_pos.add(Vec3([side * shoulder_width * 0.5, -0.15, 0.0]))
}

/// Limita a distancia ombro->punho ao comprimento do braco (evita "esticar" em falso positivo).
pub fn clamp_arm_length(shoulder: Vec3, wrist: Vec3, arm_length: f32) -> Vec3 {
    let d = wrist.sub(shoulder);
    let len = d.len();
    if len > arm_length && len > 1e-6 {
        shoulder.add(d.scale(arm_length / len))
    } else {
        wrist
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn body_with_shoulders() -> BodyVis {
        BodyVis {
            left_shoulder: Some([-0.2, 1.4, 0.0]),
            right_shoulder: Some([0.2, 1.4, 0.0]),
            left_hip: Some([-0.1, 0.95, 0.0]),
            right_hip: Some([0.1, 0.95, 0.0]),
            left_ankle: Some([-0.1, 0.05, 0.0]),
            right_ankle: Some([0.1, 0.05, 0.0]),
            ..Default::default()
        }
    }

    fn vis_frame(frame_id: u64, lw: Option<[f32; 3]>, rw: Option<[f32; 3]>) -> VisionFrame {
        VisionFrame {
            ts_us: 1,
            frame_id,
            head_pos: Some([0.0, 1.6, 0.0]),
            body: body_with_shoulders(),
            left_hand: Some(HandVis { detected: lw.is_some(), confidence: 0.9, wrist: lw, curl: [0.1; 5] }),
            right_hand: Some(HandVis { detected: rw.is_some(), confidence: 0.9, wrist: rw, curl: [0.2; 5] }),
        }
    }

    #[test]
    fn vision_moves_hand() {
        let mut f = FusionEngine::new(Calibration::default());
        let v = vis_frame(1, Some([-0.25, 1.25, -0.35]), Some([0.25, 1.25, -0.35]));
        f.update_vision(&v, 0.0, 0.033);
        let o = f.output(0.0);
        assert!((o.left_ctrl.pos.0[0] + 0.25).abs() < 0.05, "{:?}", o.left_ctrl.pos);
        assert!(!o.left_occluded);
        assert!((o.hip.pos.0[1] - 0.95).abs() < 0.05);
    }

    #[test]
    fn velocity_clamp_rejects_teleport() {
        let mut f = FusionEngine::new(Calibration::default());
        let v1 = vis_frame(1, Some([-0.2, 1.2, -0.3]), None);
        f.update_vision(&v1, 0.0, 0.033);
        let p1 = f.output(0.0).left_ctrl.pos;
        // Salto de 1m em um frame: deve ser descartado (mas a trava de braco ja limitaria;
        // aqui testamos o filtro de salto com ponto dentro do alcance do braco).
        let mut f2 = FusionEngine::new(Calibration { arm_length: 5.0, ..Default::default() });
        f2.update_vision(&v1, 0.0, 0.033);
        let before = f2.output(0.0).left_ctrl.pos;
        let v2 = vis_frame(2, Some([-0.2, 3.0, -0.3]), None); // salto > 0.25m
        f2.update_vision(&v2, 0.1, 0.033);
        let after = f2.output(0.1).left_ctrl.pos;
        assert!((after.0[1] - before.0[1]).abs() < 0.05, "before={before:?} after={after:?}");
        assert!(p1.0[1] > 1.0);
    }

    #[test]
    fn arm_length_clamp_limits_wrist() {
        let sh = Vec3([0.0, 1.4, 0.0]);
        let far = Vec3([0.0, 1.4, -2.0]);
        let clamped = clamp_arm_length(sh, far, 0.65);
        let d = clamped.sub(sh).len();
        assert!((d - 0.65).abs() < 1e-4);
    }

    #[test]
    fn occlusion_fallback_after_300ms() {
        let mut f = FusionEngine::new(Calibration::default());
        let v = vis_frame(1, Some([-0.2, 1.2, -0.3]), None);
        f.update_vision(&v, 0.0, 0.033);
        let pos_seen = f.output(0.0).left_ctrl.pos;
        // 100ms depois ainda nao oculto
        f.update_vision(&vis_frame(1, Some([-0.2, 1.2, -0.3]), None), 0.1, 0.033);
        let o = f.output(0.1);
        assert!(!o.left_occluded);
        assert!(o.left_ctrl.pos.0[0] < -0.1);
        // 500ms sem frame novo: oculto e posicao migra para descanso
        let mut last = pos_seen;
        let mut t = 0.1;
        while t < 0.5 {
            t += 0.033;
            f.update_vision(&vis_frame(1, None, None), t, 0.033);
            last = f.output(t).left_ctrl.pos;
        }
        let o = f.output(0.5);
        assert!(o.left_occluded);
        let rest = f.rest_pos(&body_with_shoulders(), true);
        assert!(last.sub(rest).len() < 0.15, "last={last:?} rest={rest:?}");
    }

    #[test]
    fn ahrs_orientation_drives_controller_quat() {
        let mut f = FusionEngine::new(Calibration::default());
        let mut pkt = SwitchVrPacket::zeroed();
        {
            let mut l = pkt.left_imu;
            l.acc = [0.0, 1.0, 0.0];
            l.gyro = [0.0, 1.0, 0.0]; // yaw
            pkt.left_imu = l;
        }
        for _ in 0..200 {
            f.update_switch_imu(&pkt, 0.005);
        }
        let o = f.output(0.0);
        let q = o.left_ctrl.quat;
        // rotacao em torno de Y: |y| > 0
        assert!(q.y.abs() > 0.05, "q={q:?}");
    }
}
