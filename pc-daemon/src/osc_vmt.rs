//! Encoder OSC minimo + envio para o VirtualMotionTracker (VMT).
//! API: https://gpsnmeajp.github.io/VirtualMotionTrackerDocument/api/
//! App -> Driver: UDP 39570. Usamos `/VMT/Room/Driver` (mao direita OpenVR, espaco Room).

use std::net::UdpSocket;

#[derive(Clone, Debug)]
pub enum OscArg {
    Int(i32),
    Float(f32),
    String(String),
}

/// Monta uma mensagem OSC 1.0 (address + type tag + argumentos big-endian, padding 4 bytes).
pub fn encode_message(address: &str, args: &[OscArg]) -> Vec<u8> {
    let mut out = Vec::with_capacity(64 + args.len() * 4);
    write_osc_string(&mut out, address);
    let mut tags = String::from(",");
    for a in args {
        tags.push(match a {
            OscArg::Int(_) => 'i',
            OscArg::Float(_) => 'f',
            OscArg::String(_) => 's',
        });
    }
    write_osc_string(&mut out, &tags);
    for a in args {
        match a {
            OscArg::Int(v) => out.extend_from_slice(&v.to_be_bytes()),
            OscArg::Float(v) => out.extend_from_slice(&v.to_be_bytes()),
            OscArg::String(v) => write_osc_string(&mut out, v),
        }
    }
    out
}

fn write_osc_string(out: &mut Vec<u8>, s: &str) {
    out.extend_from_slice(s.as_bytes());
    out.push(0);
    while out.len() % 4 != 0 {
        out.push(0);
    }
}

/// Modos do campo `enable` do VMT.
pub mod enable {
    pub const OFF: i32 = 0;
    pub const TRACKER: i32 = 1;
    pub const LEFT_CONTROLLER: i32 = 2;
    pub const RIGHT_CONTROLLER: i32 = 3;
    pub const LEFT_INDEX: i32 = 5;
    pub const RIGHT_INDEX: i32 = 6;
}

pub struct VmtSender {
    socket: Option<UdpSocket>,
    addr: String,
    dry_run: bool,
}

impl VmtSender {
    pub fn new(addr: &str, dry_run: bool) -> Self {
        let socket = UdpSocket::bind("0.0.0.0:0").ok();
        Self { socket, addr: addr.to_string(), dry_run }
    }

    /// `/VMT/Room/Driver`: int index, int enable, float timeoffset, x,y,z, qx,qy,qz,qw.
    pub fn send_tracker(&self, index: i32, enable_mode: i32, pos: [f32; 3], quat_xyzw: [f32; 4]) {
        let msg = encode_message(
            "/VMT/Room/Driver",
            &[
                OscArg::Int(index),
                OscArg::Int(enable_mode),
                OscArg::Float(0.0),
                OscArg::Float(pos[0]),
                OscArg::Float(pos[1]),
                OscArg::Float(pos[2]),
                OscArg::Float(quat_xyzw[0]),
                OscArg::Float(quat_xyzw[1]),
                OscArg::Float(quat_xyzw[2]),
                OscArg::Float(quat_xyzw[3]),
            ],
        );
        self.send(&msg);
    }

    /// `/VMT/Skeleton/Scalar`: index, boneSetIndex (0 RootAndWrist, 1 Thumb, 2 Index,
    /// 3 Middle, 4 Ring, 5 Pinky), value (0 fechado..1 aberto), 0, 0 (ints reservados).
    pub fn send_skeleton_scalar(&self, index: i32, bone_set: i32, value: f32) {
        let msg = encode_message(
            "/VMT/Skeleton/Scalar",
            &[
                OscArg::Int(index),
                OscArg::Int(bone_set),
                OscArg::Float(value),
                OscArg::Int(0),
                OscArg::Int(0),
            ],
        );
        self.send(&msg);
    }

    /// `/VMT/Input/Trigger/Click`: index, triggerIndex, timeoffset, value (1 press / 0 release).
    pub fn send_trigger_click(&self, index: i32, trigger: i32, pressed: bool) {
        let msg = encode_message(
            "/VMT/Input/Trigger/Click",
            &[
                OscArg::Int(index),
                OscArg::Int(trigger),
                OscArg::Float(0.0),
                OscArg::Int(if pressed { 1 } else { 0 }),
            ],
        );
        self.send(&msg);
    }

    /// `/VMT/Input/Joystick/Click`: index, joystickIndex, timeoffset, value (1 press / 0 release).
    pub fn send_joystick_click(&self, index: i32, stick: i32, pressed: bool) {
        let msg = encode_message(
            "/VMT/Input/Joystick/Click",
            &[
                OscArg::Int(index),
                OscArg::Int(stick),
                OscArg::Float(0.0),
                OscArg::Int(if pressed { 1 } else { 0 }),
            ],
        );
        self.send(&msg);
    }

    /// `/VMT/Skeleton/Apply`: index, timeoffset float.
    pub fn send_skeleton_apply(&self, index: i32) {
        let msg = encode_message(
            "/VMT/Skeleton/Apply",
            &[OscArg::Int(index), OscArg::Float(0.0)],
        );
        self.send(&msg);
    }

    /// `/VMT/Input/Button`: index, buttonIndex, timeoffset, value (1 press / 0 release).
    pub fn send_button(&self, index: i32, button: i32, pressed: bool) {
        let msg = encode_message(
            "/VMT/Input/Button",
            &[
                OscArg::Int(index),
                OscArg::Int(button),
                OscArg::Float(0.0),
                OscArg::Int(if pressed { 1 } else { 0 }),
            ],
        );
        self.send(&msg);
    }

    /// `/VMT/Input/Trigger`: index, triggerIndex, timeoffset, value (0.0..1.0).
    pub fn send_trigger(&self, index: i32, trigger: i32, value: f32) {
        let msg = encode_message(
            "/VMT/Input/Trigger",
            &[
                OscArg::Int(index),
                OscArg::Int(trigger),
                OscArg::Float(0.0),
                OscArg::Float(value.clamp(0.0, 1.0)),
            ],
        );
        self.send(&msg);
    }

    /// `/VMT/Input/Joystick`: index, joystickIndex, timeoffset, x, y (-1.0..1.0).
    pub fn send_joystick(&self, index: i32, stick: i32, x: f32, y: f32) {
        let msg = encode_message(
            "/VMT/Input/Joystick",
            &[
                OscArg::Int(index),
                OscArg::Int(stick),
                OscArg::Float(0.0),
                OscArg::Float(x.clamp(-1.0, 1.0)),
                OscArg::Float(y.clamp(-1.0, 1.0)),
            ],
        );
        self.send(&msg);
    }

    /// `/VMT/Joint/Driver`: igual ao Room/Driver + serial ("HMD") para seguir outro device.
    pub fn send_joint(&self, index: i32, enable_mode: i32, pos: [f32; 3], quat_xyzw: [f32; 4], serial: &str) {
        let msg = encode_message(
            "/VMT/Joint/Driver",
            &[
                OscArg::Int(index),
                OscArg::Int(enable_mode),
                OscArg::Float(0.0),
                OscArg::Float(pos[0]),
                OscArg::Float(pos[1]),
                OscArg::Float(pos[2]),
                OscArg::Float(quat_xyzw[0]),
                OscArg::Float(quat_xyzw[1]),
                OscArg::Float(quat_xyzw[2]),
                OscArg::Float(quat_xyzw[3]),
                OscArg::String(serial.to_string()),
            ],
        );
        self.send(&msg);
    }

    pub fn send_raw(&self, msg: &[u8]) {
        self.send(msg);
    }

    fn send(&self, msg: &[u8]) {
        if self.dry_run {
            return;
        }
        if let Some(sock) = &self.socket {
            let _ = sock.send_to(msg, &self.addr);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn osc_string_padding() {
        let mut v = Vec::new();
        write_osc_string(&mut v, "/VMT/Room/Unity"); // 15 + null = 16
        assert_eq!(v.len(), 16);
        assert_eq!(v[15], 0);
        let mut v2 = Vec::new();
        write_osc_string(&mut v2, "/abc"); // 4 + null = 5 -> 8
        assert_eq!(v2.len(), 8);
    }

    #[test]
    fn osc_message_layout() {
        let msg = encode_message("/VMT/Room/Unity", &[OscArg::Int(1), OscArg::Float(-0.5)]);
        assert_eq!(msg.len(), 28);
        assert_eq!(&msg[16..20], b",if\0");
        assert_eq!(&msg[20..24], &1i32.to_be_bytes());
        assert_eq!(&msg[24..28], &(-0.5f32).to_be_bytes());
    }

    #[test]
    fn tracker_message_has_10_args() {
        let m = encode_message(
            "/VMT/Room/Driver",
            &[
                OscArg::Int(0),
                OscArg::Int(1),
                OscArg::Float(0.0),
                OscArg::Float(0.0),
                OscArg::Float(1.6),
                OscArg::Float(0.0),
                OscArg::Float(0.0),
                OscArg::Float(0.0),
                OscArg::Float(0.0),
                OscArg::Float(1.0),
            ],
        );
        // addr "/VMT/Room/Driver" = 16+1=17 -> 20 bytes; tags ",iifffffff" = 10+1=11 -> 12; args 40
        assert_eq!(m.len(), 72);
        assert_eq!(&m[20..24], b",iif");
    }

    #[test]
    fn skeleton_scalar_message_layout() {
        let m = encode_message(
            "/VMT/Skeleton/Scalar",
            &[
                OscArg::Int(2),
                OscArg::Int(1),
                OscArg::Float(0.5),
                OscArg::Int(0),
                OscArg::Int(0),
            ],
        );
        // addr 21+1=22 -> 24; tags ",iifii" = 6+1=7 -> 8; args 20 -> total 52
        assert_eq!(m.len(), 52);
        assert_eq!(&m[24..32], b",iifii\0\0");
    }

    #[test]
    fn input_messages_layout() {
        let b = encode_message(
            "/VMT/Input/Button",
            &[OscArg::Int(1), OscArg::Int(1), OscArg::Float(0.0), OscArg::Int(1)],
        );
        // addr 17+1=18->20; tags ",iifi"=5+1=6->8; args 16 -> 44
        assert_eq!(b.len(), 44);
        assert_eq!(&b[20..28], b",iifi\0\0\0");
        let j = encode_message(
            "/VMT/Input/Joystick",
            &[OscArg::Int(1), OscArg::Int(1), OscArg::Float(0.0), OscArg::Float(0.5), OscArg::Float(-0.5)],
        );
        // addr 19+1=20->20; tags ",iifff"=6+1=7->8; args 20 -> 48
        assert_eq!(j.len(), 48);
    }

    #[test]
    fn joint_message_string_arg() {
        let m = encode_message(
            "/VMT/Joint/Driver",
            &[OscArg::Int(1), OscArg::String("HMD".into())],
        );
        // addr 17+1=18 -> 20; tags ",is" = 3+1=4; args: int 4 + "HMD\0" = 4
        assert_eq!(m.len(), 32);
        assert_eq!(&m[20..24], b",is\0");
        assert_eq!(&m[28..32], b"HMD\0");
    }
}
