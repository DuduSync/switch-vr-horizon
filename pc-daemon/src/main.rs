//! SwitchVR-Horizon — daemon do PC.
//! Escuta IMUs/botoes do Switch (UDP 29750) e visao MediaPipe (UDP 29740),
//! funde tudo e envia poses por OSC para o VirtualMotionTracker (UDP 39570).

mod filters;
mod fusion;
mod input;
mod opentrack;
mod osc_vmt;
mod protocol;

use std::env;
use std::net::UdpSocket;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use fusion::{Calibration, FusionEngine, VisionFrame};
use opentrack::OpenTrackSender;
use osc_vmt::{enable, VmtSender};
use protocol::SwitchVrPacket;

struct Shared {
    latest_switch: Mutex<Option<SwitchVrPacket>>,
    switch_count: AtomicU64,
    switch_invalid: AtomicU64,
    switch_lost: AtomicU64,
    last_seq: Mutex<Option<u32>>,
    latest_vision: Mutex<Option<VisionFrame>>,
    vision_count: AtomicU64,
    vision_invalid: AtomicU64,
    vision_last: Mutex<Option<Instant>>,
}

fn env_or(key: &str, default: &str) -> String {
    env::var(key).unwrap_or_else(|_| default.to_string())
}

fn main() {
    let switch_bind = env_or("SWVR_SWITCH_BIND", "0.0.0.0:29750");
    let vision_bind = env_or("SWVR_VISION_BIND", "127.0.0.1:29740");
    let vmt_addr = env_or("SWVR_VMT_ADDR", "127.0.0.1:39570");
    let dry_run = env_or("SWVR_DRY_RUN", "0") == "1";
    let stats_secs: u64 = env_or("SWVR_STATS_SECS", "2").parse().unwrap_or(2);
    let opentrack_enabled = env_or("SWVR_OPENTRACK", "1") != "0";
    let opentrack_addr = env_or("SWVR_OPENTRACK_ADDR", "127.0.0.1:4242");
    let opentrack_pos = env_or("SWVR_OPENTRACK_POS", "1") != "0";
    let opentrack_base_y: f32 = env_or("SWVR_OPENTRACK_BASE_Y", "1.6").parse().unwrap_or(1.6);

    let shared = Arc::new(Shared {
        latest_switch: Mutex::new(None),
        switch_count: AtomicU64::new(0),
        switch_invalid: AtomicU64::new(0),
        switch_lost: AtomicU64::new(0),
        last_seq: Mutex::new(None),
        latest_vision: Mutex::new(None),
        vision_count: AtomicU64::new(0),
        vision_invalid: AtomicU64::new(0),
        vision_last: Mutex::new(None),
    });

    // Thread 1: pacotes binarios do Switch.
    {
        let sh = shared.clone();
        let bind = switch_bind.clone();
        thread::spawn(move || {
            let sock = match UdpSocket::bind(&bind) {
                Ok(s) => s,
                Err(e) => {
                    eprintln!("[switch] falha ao abrir UDP {bind}: {e}");
                    return;
                }
            };
            let _ = sock.set_read_timeout(Some(Duration::from_millis(200)));
            let mut buf = [0u8; 512];
            loop {
                match sock.recv_from(&mut buf) {
                    Ok((n, _src)) => {
                        if let Some(pkt) = SwitchVrPacket::decode(&buf[..n]) {
                            {
                                let mut last = sh.last_seq.lock().unwrap();
                                if let Some(prev) = *last {
                                    let diff = pkt.seq.wrapping_sub(prev);
                                    if diff > 1 && diff < 2000 {
                                        sh.switch_lost.fetch_add((diff - 1) as u64, Ordering::Relaxed);
                                    }
                                }
                                *last = Some(pkt.seq);
                            }
                            *sh.latest_switch.lock().unwrap() = Some(pkt);
                            sh.switch_count.fetch_add(1, Ordering::Relaxed);
                        } else {
                            sh.switch_invalid.fetch_add(1, Ordering::Relaxed);
                        }
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock || e.kind() == std::io::ErrorKind::TimedOut => {}
                    Err(e) => {
                        eprintln!("[switch] erro recv: {e}");
                    }
                }
            }
        });
    }

    // Thread 2: JSON da visao.
    {
        let sh = shared.clone();
        let bind = vision_bind.clone();
        thread::spawn(move || {
            let sock = match UdpSocket::bind(&bind) {
                Ok(s) => s,
                Err(e) => {
                    eprintln!("[vision] falha ao abrir UDP {bind}: {e}");
                    return;
                }
            };
            let _ = sock.set_read_timeout(Some(Duration::from_millis(200)));
            let mut buf = [0u8; 65536];
            loop {
                match sock.recv_from(&mut buf) {
                    Ok((n, _src)) => match serde_json::from_slice::<VisionFrame>(&buf[..n]) {
                        Ok(v) => {
                            *sh.latest_vision.lock().unwrap() = Some(v);
                            *sh.vision_last.lock().unwrap() = Some(Instant::now());
                            sh.vision_count.fetch_add(1, Ordering::Relaxed);
                        }
                        Err(_) => {
                            sh.vision_invalid.fetch_add(1, Ordering::Relaxed);
                        }
                    },
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock || e.kind() == std::io::ErrorKind::TimedOut => {}
                    Err(e) => eprintln!("[vision] erro recv: {e}"),
                }
            }
        });
    }

    println!(
        "[pc-daemon] switch={switch_bind} vision={vision_bind} vmt={vmt_addr} dry_run={dry_run} opentrack={} ({opentrack_addr})",
        if opentrack_enabled { "on" } else { "off" }
    );

    let mut fusion = FusionEngine::new(Calibration::default());
    let vmt = VmtSender::new(&vmt_addr, dry_run);
    let opentrack = OpenTrackSender::new(&opentrack_addr, dry_run || !opentrack_enabled);
    let start = Instant::now();
    let mut last_seq: Option<u32> = None;
    let mut last_ts_us: Option<u64> = None;
    let mut tick: u32 = 0;
    let mut last_stats = Instant::now();
    let mut last_stats_switch = 0u64;
    let mut last_stats_vision = 0u64;
    let empty_vision = VisionFrame::default();
    let tick_period = Duration::from_micros(5000); // 200 Hz
    let mut next_tick = Instant::now();

    loop {
        let now = Instant::now();
        let now_s = (now - start).as_secs_f32();

        // IMU: so atualiza AHRS quando chega pacote novo.
        let pkt_opt = *shared.latest_switch.lock().unwrap();
        if let Some(pkt) = pkt_opt {
            let seq = pkt.seq;
            if last_seq != Some(seq) {
                let ts = pkt.timestamp_us;
                let dt = match last_ts_us {
                    Some(prev) if ts > prev => ((ts - prev) as f32 / 1_000_000.0).clamp(0.0005, 0.1),
                    _ => 0.005,
                };
                fusion.update_switch_imu(&pkt, dt);
                last_seq = Some(seq);
                last_ts_us = Some(ts);
            }
        }

        // Visao: passa o ultimo frame (ou vazio na primeira vez) todo tick para animar fallback.
        let vision_copy = shared.latest_vision.lock().unwrap().clone();
        match &vision_copy {
            Some(v) => fusion.update_vision(v, now_s, 0.005),
            None => fusion.update_vision(&empty_vision, now_s, 0.005),
        }

        // OSC a 100 Hz (1 a cada 2 ticks).
        if tick % 2 == 0 {
            let out = fusion.output(now_s);
            vmt.send_tracker(0, enable::TRACKER, out.hmd.pos_array(), out.hmd.quat_xyzw());
            vmt.send_tracker(1, enable::LEFT_INDEX, out.left_ctrl.pos_array(), out.left_ctrl.quat_xyzw());
            vmt.send_tracker(2, enable::RIGHT_INDEX, out.right_ctrl.pos_array(), out.right_ctrl.quat_xyzw());
            vmt.send_tracker(3, enable::TRACKER, out.hip.pos_array(), out.hip.quat_xyzw());
            vmt.send_tracker(4, enable::TRACKER, out.left_foot.pos_array(), out.left_foot.quat_xyzw());
            vmt.send_tracker(5, enable::TRACKER, out.right_foot.pos_array(), out.right_foot.quat_xyzw());
            // Dedos: VMT Skeletal Input (value 0 fechado .. 1 aberto) -> envia 1 - curl.
            for (h, curls) in [(1, &out.curls[0]), (2, &out.curls[1])] {
                for finger in 0..5 {
                    vmt.send_skeleton_scalar(h, finger as i32 + 1, 1.0 - curls[finger]);
                }
                vmt.send_skeleton_apply(h);
            }
            // Botoes/analogicos dos Joy-Cons -> inputs Index-compatible do VMT.
            if let Some(pkt) = pkt_opt {
                let (lb, rb, ls, rs) = {
                    let p = pkt;
                    (p.left_buttons, p.right_buttons, p.left_stick, p.right_stick)
                };
                input::send_controller_input(&vmt, 1, true, lb, ls);
                input::send_controller_input(&vmt, 2, false, rb, rs);
            }
            // HMD -> VRto3D via OpenTrack UDP (rotacao do IMU + posicao da visao se habilitado).
            let mut delta = [0.0f32; 3];
            if opentrack_pos {
                let p = out.hmd.pos.0;
                delta = [p[0], p[1] - opentrack_base_y, p[2]];
            }
            opentrack.send_hmd(out.hmd.quat, delta);
        }
        tick = tick.wrapping_add(1);
        last_stats = stat_line(
            last_stats,
            stats_secs,
            &shared,
            &mut last_stats_switch,
            &mut last_stats_vision,
            &fusion,
            now_s,
            &vmt,
        );

        next_tick += tick_period;
        let sleep_for = next_tick.saturating_duration_since(Instant::now());
        if !sleep_for.is_zero() {
            thread::sleep(sleep_for);
        } else {
            next_tick = Instant::now();
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn stat_line(
    mut last_stats: Instant,
    stats_secs: u64,
    shared: &Shared,
    last_switch: &mut u64,
    last_vision: &mut u64,
    fusion: &FusionEngine,
    now_s: f32,
    _vmt: &VmtSender,
) -> Instant {
    if last_stats.elapsed() < Duration::from_secs(stats_secs.max(1)) {
        return last_stats;
    }
    let sc = shared.switch_count.load(Ordering::Relaxed);
    let vc = shared.vision_count.load(Ordering::Relaxed);
    let lost = shared.switch_lost.load(Ordering::Relaxed);
    let sexp = shared.switch_invalid.load(Ordering::Relaxed);
    let vexp = shared.vision_invalid.load(Ordering::Relaxed);
    let out = fusion.output(now_s);
    println!(
        "[stats] switch={:.0}pkt/s (perdidos={lost} invalidos={sexp}) vision={:.1}fps (invalidos={vexp}) | hmd=({:.2},{:.2},{:.2}) maeoE=({:.2},{:.2},{:.2}) occl={} curlE={:?}",
        (sc - *last_switch) as f64 / last_stats.elapsed().as_secs_f64(),
        (vc - *last_vision) as f64 / last_stats.elapsed().as_secs_f64(),
        out.hmd.pos.0[0], out.hmd.pos.0[1], out.hmd.pos.0[2],
        out.left_ctrl.pos.0[0], out.left_ctrl.pos.0[1], out.left_ctrl.pos.0[2],
        out.left_occluded,
        out.curls[0].iter().map(|c| (c * 10.0).round() / 10.0).collect::<Vec<_>>(),
    );
    *last_switch = sc;
    *last_vision = vc;
    last_stats = Instant::now();
    last_stats
}
