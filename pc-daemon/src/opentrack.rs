//! Envia a pose do HMD (quaternion do IMU + posicao da visao) para o VRto3D
//! via protocolo OpenTrack UDP (48 bytes: 6 doubles little-endian XYZ + Yaw/Pitch/Roll).
//!
//! VRto3D (vrto3d/src/hmd_device_driver.cpp) le esse pacote em `open_track_port` (default 4242)
//! e aplica: rotacao = Rz(Roll) * Ry(-Yaw) * Rx(Pitch); posicao = (-X/100, -Y/100, Z/100) m.

use std::net::UdpSocket;

use crate::filters::Quat;

/// Extrai (yaw, pitch, roll) em graus de um quaternion OpenVR (Y para cima, -Z frente).
/// yaw em torno de Y (positivo = olhar para a esquerda), pitch em torno de X (positivo = olhar para cima),
/// roll em torno de Z.
pub fn quat_to_euler_deg(q: Quat) -> (f32, f32, f32) {
    let q = q.normalized();
    let (w, x, y, z) = (q.w, q.x, q.y, q.z);
    let sinp = (2.0 * (w * x - y * z)).clamp(-1.0, 1.0);
    let pitch = sinp.asin();
    // Ordem YXZ (yaw em Y, pitch em X, roll em Z).
    let yaw = (2.0 * (w * y + x * z)).atan2(1.0 - 2.0 * (x * x + y * y));
    let roll = (2.0 * (w * z + x * y)).atan2(1.0 - 2.0 * (x * x + z * z));
    (yaw.to_degrees(), pitch.to_degrees(), roll.to_degrees())
}

/// Converte um deslocamento em metros no espaco OpenVR para o XYZ em cm do OpenTrack
/// (inverso do mapeamento do VRto3D: pos_vr = (-X/100, -Y/100, Z/100)).
pub fn pos_to_opentrack_cm(dx: f32, dy: f32, dz: f32) -> [f64; 3] {
    [(-dx * 100.0) as f64, (-dy * 100.0) as f64, (dz * 100.0) as f64]
}

pub struct OpenTrackSender {
    socket: Option<UdpSocket>,
    addr: String,
    dry_run: bool,
    sent: std::cell::Cell<u64>,
}

impl OpenTrackSender {
    pub fn new(addr: &str, dry_run: bool) -> Self {
        let socket = UdpSocket::bind("0.0.0.0:0").ok();
        Self { socket, addr: addr.to_string(), dry_run, sent: std::cell::Cell::new(0) }
    }

    pub fn sent_count(&self) -> u64 {
        self.sent.get()
    }

    /// Envia X,Y,Z (cm) e Yaw,Pitch,Roll (graus) já no formato esperado pelo VRto3D.
    pub fn send_pose(&self, x_cm: f64, y_cm: f64, z_cm: f64, yaw_deg: f64, pitch_deg: f64, roll_deg: f64) {
        let mut buf = [0u8; 48];
        let vals = [x_cm, y_cm, z_cm, yaw_deg, pitch_deg, roll_deg];
        for (i, v) in vals.iter().enumerate() {
            buf[i * 8..i * 8 + 8].copy_from_slice(&v.to_le_bytes());
        }
        if self.dry_run {
            return;
        }
        if let Some(sock) = &self.socket {
            if sock.send_to(&buf, &self.addr).is_ok() {
                self.sent.set(self.sent.get() + 1);
            }
        }
    }

    /// Envia a pose do HMD já convertida: quaternion OpenVR -> YPR do VRto3D.
    pub fn send_hmd(&self, q: Quat, pos_delta_m: [f32; 3]) {
        let (yaw, pitch, roll) = quat_to_euler_deg(q);
        let [x, y, z] = pos_to_opentrack_cm(pos_delta_m[0], pos_delta_m[1], pos_delta_m[2]);
        // VRto3D aplica Ry(-Yaw); por isso enviamos Yaw = -yaw_ours.
        self.send_pose(x, y, z, -(yaw as f64), pitch as f64, roll as f64);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn quat_axis_y(deg: f32) -> Quat {
        let h = (deg * std::f32::consts::PI / 180.0) * 0.5;
        Quat { w: h.cos(), x: 0.0, y: h.sin(), z: 0.0 }
    }

    fn quat_axis_x(deg: f32) -> Quat {
        let h = (deg * std::f32::consts::PI / 180.0) * 0.5;
        Quat { w: h.cos(), x: h.sin(), y: 0.0, z: 0.0 }
    }

    fn quat_axis_z(deg: f32) -> Quat {
        let h = (deg * std::f32::consts::PI / 180.0) * 0.5;
        Quat { w: h.cos(), x: 0.0, y: 0.0, z: h.sin() }
    }

    #[test]
    fn identity_gives_zero_euler() {
        let (y, p, r) = quat_to_euler_deg(Quat::identity());
        assert!(y.abs() < 1e-3 && p.abs() < 1e-3 && r.abs() < 1e-3);
    }

    #[test]
    fn extracts_yaw_pitch_roll() {
        let (y, p, r) = quat_to_euler_deg(quat_axis_y(90.0));
        assert!((y - 90.0).abs() < 0.1, "yaw={y}");
        assert!(p.abs() < 0.1 && r.abs() < 1.0, "p={p} r={r}");

        let (y, p, r) = quat_to_euler_deg(quat_axis_x(30.0));
        assert!(y.abs() < 0.1, "yaw={y}");
        assert!((p - 30.0).abs() < 0.1, "pitch={p}");
        assert!(r.abs() < 0.1, "roll={r}");

        let (y, p, r) = quat_to_euler_deg(quat_axis_z(45.0));
        assert!(y.abs() < 0.1 && p.abs() < 0.1, "y={y} p={p}");
        assert!((r - 45.0).abs() < 0.1, "roll={r}");
    }

    #[test]
    fn position_mapping_inverts_vrto3d() {
        let [x, y, z] = pos_to_opentrack_cm(1.0, 0.5, -2.0);
        assert!((x + 100.0).abs() < 1e-6);
        assert!((y + 50.0).abs() < 1e-6);
        assert!((z + 200.0).abs() < 1e-6);
        // VRto3D: (-X/100, -Y/100, Z/100) -> (dx, dy, dz)
        assert!(((-x / 100.0) - 1.0).abs() < 1e-9);
        assert!(((-y / 100.0) - 0.5).abs() < 1e-9);
        assert!((z / 100.0 + 2.0).abs() < 1e-9);
    }

    #[test]
    fn packet_is_48_bytes_and_little_endian() {
        // checa o formato do pacote montado manualmente (mesma logica do send_pose)
        let vals = [1.0f64, 2.0, 3.0, 4.0, 5.0, 6.0];
        let mut buf = [0u8; 48];
        for (i, v) in vals.iter().enumerate() {
            buf[i * 8..i * 8 + 8].copy_from_slice(&v.to_le_bytes());
        }
        assert_eq!(buf.len(), 48);
        assert_eq!(f64::from_le_bytes(buf[0..8].try_into().unwrap()), 1.0);
        assert_eq!(f64::from_le_bytes(buf[40..48].try_into().unwrap()), 6.0);
    }
}
