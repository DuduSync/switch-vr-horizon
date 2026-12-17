//! Protocolo binario Switch -> PC (`SwitchVrPacket`, 168 bytes, little-endian).

pub const MAGIC: u32 = 0x5357_5652; // "SWVR"
pub const PACKET_SIZE: usize = 168;

#[repr(C, packed)]
#[derive(Copy, Clone)]
pub struct ImuData {
    pub acc: [f32; 3],
    pub gyro: [f32; 3],
    pub quat: [f32; 4], // w, x, y, z
}

impl ImuData {
    pub const SIZE: usize = 40;

    pub fn zeroed() -> Self {
        Self { acc: [0.0; 3], gyro: [0.0; 3], quat: [1.0, 0.0, 0.0, 0.0] }
    }
}

#[repr(C, packed)]
#[derive(Copy, Clone)]
pub struct SwitchVrPacket {
    pub magic: u32,
    pub seq: u32,
    pub timestamp_us: u64,
    pub hmd: ImuData,
    pub left_imu: ImuData,
    pub right_imu: ImuData,
    pub left_buttons: u64,
    pub right_buttons: u64,
    pub left_stick: [i32; 2],
    pub right_stick: [i32; 2],
}

impl SwitchVrPacket {
    pub fn zeroed() -> Self {
        Self {
            magic: MAGIC,
            seq: 0,
            timestamp_us: 0,
            hmd: ImuData::zeroed(),
            left_imu: ImuData::zeroed(),
            right_imu: ImuData::zeroed(),
            left_buttons: 0,
            right_buttons: 0,
            left_stick: [0, 0],
            right_stick: [0, 0],
        }
    }

    /// Decodifica um pacote vindo da rede (little-endian). Retorna None se tamanho/magic invalidos.
    pub fn decode(buf: &[u8]) -> Option<Self> {
        if buf.len() != PACKET_SIZE {
            return None;
        }
        let magic = u32::from_le_bytes(buf[0..4].try_into().ok()?);
        if magic != MAGIC {
            return None;
        }
        let mut p = Self::zeroed();
        p.magic = magic;
        p.seq = u32::from_le_bytes(buf[4..8].try_into().ok()?);
        p.timestamp_us = u64::from_le_bytes(buf[8..16].try_into().ok()?);
        p.hmd = decode_imu(&buf[16..56])?;
        p.left_imu = decode_imu(&buf[56..96])?;
        p.right_imu = decode_imu(&buf[96..136])?;
        p.left_buttons = u64::from_le_bytes(buf[136..144].try_into().ok()?);
        p.right_buttons = u64::from_le_bytes(buf[144..152].try_into().ok()?);
        p.left_stick = [
            i32::from_le_bytes(buf[152..156].try_into().ok()?),
            i32::from_le_bytes(buf[156..160].try_into().ok()?),
        ];
        p.right_stick = [
            i32::from_le_bytes(buf[160..164].try_into().ok()?),
            i32::from_le_bytes(buf[164..168].try_into().ok()?),
        ];
        Some(p)
    }

    pub fn encode(&self) -> [u8; PACKET_SIZE] {
        let mut out = [0u8; PACKET_SIZE];
        out[0..4].copy_from_slice(&MAGIC.to_le_bytes());
        out[4..8].copy_from_slice(&{ let v = self.seq; v }.to_le_bytes());
        out[8..16].copy_from_slice(&{ let v = self.timestamp_us; v }.to_le_bytes());
        encode_imu(&self.hmd, &mut out[16..56]);
        encode_imu(&self.left_imu, &mut out[56..96]);
        encode_imu(&self.right_imu, &mut out[96..136]);
        out[136..144].copy_from_slice(&{ let v = self.left_buttons; v }.to_le_bytes());
        out[144..152].copy_from_slice(&{ let v = self.right_buttons; v }.to_le_bytes());
        out[152..156].copy_from_slice(&{ let v = self.left_stick[0]; v }.to_le_bytes());
        out[156..160].copy_from_slice(&{ let v = self.left_stick[1]; v }.to_le_bytes());
        out[160..164].copy_from_slice(&{ let v = self.right_stick[0]; v }.to_le_bytes());
        out[164..168].copy_from_slice(&{ let v = self.right_stick[1]; v }.to_le_bytes());
        out
    }
}

fn decode_imu(b: &[u8]) -> Option<ImuData> {
    if b.len() != ImuData::SIZE {
        return None;
    }
    let f = |i: usize| f32::from_le_bytes(b[i..i + 4].try_into().unwrap());
    Some(ImuData {
        acc: [f(0), f(4), f(8)],
        gyro: [f(12), f(16), f(20)],
        quat: [f(24), f(28), f(32), f(36)],
    })
}

fn encode_imu(imu: &ImuData, out: &mut [u8]) {
    let a = imu.acc;
    let g = imu.gyro;
    let q = imu.quat;
    for (i, v) in a.iter().chain(g.iter()).chain(q.iter()).enumerate() {
        out[i * 4..i * 4 + 4].copy_from_slice(&v.to_le_bytes());
    }
}

// Garante o layout packed da spec em tempo de compilacao.
const _: () = {
    assert!(core::mem::size_of::<ImuData>() == ImuData::SIZE);
    assert!(core::mem::size_of::<SwitchVrPacket>() == PACKET_SIZE);
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_packet() {
        let mut p = SwitchVrPacket::zeroed();
        p.seq = 42;
        p.timestamp_us = 123_456_789;
        p.hmd.acc = [0.0, 1.0, 0.0];
        p.hmd.gyro = [0.1, -0.2, 0.3];
        p.hmd.quat = [1.0, 0.0, 0.0, 0.0];
        p.left_imu.acc = [0.01, 0.02, 0.03];
        p.right_imu.gyro = [-1.0, 2.0, -3.0];
        p.left_buttons = 0xdead_beef_cafe;
        p.right_buttons = 0x1234_5678;
        p.left_stick = [-32768, 32767];
        p.right_stick = [12, -34];

        let bytes = p.encode();
        assert_eq!(bytes.len(), 168);
        let d = SwitchVrPacket::decode(&bytes).expect("decode");
        // Campos packed precisam ser copiados por valor antes de comparar.
        let (seq, ts, hab, hgy, lab, rgy, lb, rb) = (
            d.seq,
            d.timestamp_us,
            d.hmd.acc,
            d.hmd.gyro,
            d.left_imu.acc,
            d.right_imu.gyro,
            d.left_buttons,
            d.right_buttons,
        );
        let (ls, rs) = (d.left_stick, d.right_stick);
        assert_eq!(seq, 42);
        assert_eq!(ts, 123_456_789);
        assert_eq!(hab, [0.0, 1.0, 0.0]);
        assert_eq!(hgy, [0.1, -0.2, 0.3]);
        assert_eq!(lab, [0.01, 0.02, 0.03]);
        assert_eq!(rgy, [-1.0, 2.0, -3.0]);
        assert_eq!(lb, 0xdead_beef_cafe);
        assert_eq!(rb, 0x1234_5678);
        assert_eq!(ls, [-32768, 32767]);
        assert_eq!(rs, [12, -34]);
    }

    #[test]
    fn rejects_bad_magic_and_size() {
        let mut bytes = SwitchVrPacket::zeroed().encode();
        bytes[0] ^= 0xff;
        assert!(SwitchVrPacket::decode(&bytes).is_none());
        assert!(SwitchVrPacket::decode(&[0u8; 10]).is_none());
    }

    #[test]
    fn magic_is_ascii_swvr_big_endian() {
        // Spec: 0x53575652 ("SWVR" lido em big-endian); vai no fio em little-endian como u32.
        assert_eq!(MAGIC, u32::from_be_bytes(*b"SWVR"));
        assert_eq!(MAGIC.to_le_bytes(), *b"RVWS");
    }
}
