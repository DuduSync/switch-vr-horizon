//! Mapeamento de botoes/analogicos dos Joy-Cons (bitmask libnx `HidNpadButton`) para
//! inputs de controller Index-compatible do VMT (OSC).
//!
//! Indices VMT (Index-compatible):
//!   Button: 0 System, 1 A, 3 B
//!   Trigger: 0 Trigger, 1 Grip
//!   Joystick: 0 Trackpad, 1 Thumb
//! Bitmask libnx: A=0, B=1, X=2, Y=3, StickL=4, StickR=5, L=6, R=7, ZL=8, ZR=9,
//!   Plus=10, Minus=11, Left=12, Up=13, Right=14, Down=15.

use crate::osc_vmt::VmtSender;

pub const BTN_A: u64 = 1 << 0;
pub const BTN_B: u64 = 1 << 1;
pub const BTN_X: u64 = 1 << 2;
pub const BTN_Y: u64 = 1 << 3;
pub const BTN_STICK_L: u64 = 1 << 4;
pub const BTN_STICK_R: u64 = 1 << 5;
pub const BTN_L: u64 = 1 << 6;
pub const BTN_R: u64 = 1 << 7;
pub const BTN_ZL: u64 = 1 << 8;
pub const BTN_ZR: u64 = 1 << 9;
pub const BTN_PLUS: u64 = 1 << 10;
pub const BTN_MINUS: u64 = 1 << 11;

pub const DEADZONE: f32 = 0.08;

/// Normaliza o analogico bruto do Switch (-32768..32767) para -1..1 com deadzone.
pub fn normalize_stick(v: i32) -> f32 {
    let f = (v as f32 / 32767.0).clamp(-1.0, 1.0);
    if f.abs() < DEADZONE {
        0.0
    } else {
        f
    }
}

fn pressed(buttons: u64, bit: u64) -> bool {
    buttons & bit != 0
}

/// Envia todos os inputs de um Joy-Con (index VMT 1 = esquerdo, 2 = direito).
pub fn send_controller_input(
    vmt: &VmtSender,
    vmt_index: i32,
    is_left: bool,
    buttons: u64,
    stick: [i32; 2],
) {
    let (zl, zr) = if is_left { (BTN_ZL, BTN_ZL) } else { (BTN_ZR, BTN_ZR) };
    let (grip_bit, stick_btn, sys_bit) = if is_left {
        (BTN_L, BTN_STICK_L, BTN_MINUS)
    } else {
        (BTN_R, BTN_STICK_R, BTN_PLUS)
    };

    // Trigger (0) e Grip (1) como botoes analogicos 0/1 + click.
    let trig = pressed(buttons, zl);
    vmt.send_trigger(vmt_index, 0, if trig { 1.0 } else { 0.0 });
    vmt.send_trigger_click(vmt_index, 0, trig);
    let grip = pressed(buttons, grip_bit);
    vmt.send_trigger(vmt_index, 1, if grip { 1.0 } else { 0.0 });
    let _ = zr;

    // System.
    vmt.send_button(vmt_index, 0, pressed(buttons, sys_bit));

    if !is_left {
        // Lado direito: A (1) e B (3).
        vmt.send_button(vmt_index, 1, pressed(buttons, BTN_A));
        vmt.send_button(vmt_index, 3, pressed(buttons, BTN_B));
    }

    // Thumbstick (Joystick 1) + click.
    vmt.send_joystick(vmt_index, 1, normalize_stick(stick[0]), normalize_stick(stick[1]));
    vmt.send_joystick_click(vmt_index, 1, pressed(buttons, stick_btn));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn normalizes_stick_with_deadzone() {
        assert_eq!(normalize_stick(0), 0.0);
        assert_eq!(normalize_stick(1000), 0.0);
        assert!((normalize_stick(32767) - 1.0).abs() < 1e-6);
        assert!((normalize_stick(-32768) + 1.0).abs() < 1e-6);
    }

    #[test]
    fn button_bits_match_libnx() {
        assert_eq!(BTN_A, 1);
        assert_eq!(BTN_ZL, 256);
        assert_eq!(BTN_MINUS, 2048);
    }
}
