//! One Euro Filter + AHRS (Mahony simplificado, sem magnetometro) + quaternions.

#[derive(Copy, Clone, Debug, Default)]
pub struct Vec3(pub [f32; 3]);

impl Vec3 {
    pub fn new(x: f32, y: f32, z: f32) -> Self {
        Self([x, y, z])
    }
    pub fn add(self, o: Vec3) -> Vec3 {
        Vec3([self.0[0] + o.0[0], self.0[1] + o.0[1], self.0[2] + o.0[2]])
    }
    pub fn sub(self, o: Vec3) -> Vec3 {
        Vec3([self.0[0] - o.0[0], self.0[1] - o.0[1], self.0[2] - o.0[2]])
    }
    pub fn scale(self, s: f32) -> Vec3 {
        Vec3([self.0[0] * s, self.0[1] * s, self.0[2] * s])
    }
    pub fn dot(self, o: Vec3) -> f32 {
        self.0[0] * o.0[0] + self.0[1] * o.0[1] + self.0[2] * o.0[2]
    }
    pub fn cross(self, o: Vec3) -> Vec3 {
        Vec3([
            self.0[1] * o.0[2] - self.0[2] * o.0[1],
            self.0[2] * o.0[0] - self.0[0] * o.0[2],
            self.0[0] * o.0[1] - self.0[1] * o.0[0],
        ])
    }
    pub fn len(self) -> f32 {
        self.dot(self).sqrt()
    }
    pub fn normalized(self) -> Vec3 {
        let l = self.len();
        if l > 1e-8 { self.scale(1.0 / l) } else { Vec3([0.0, 0.0, 0.0]) }
    }
}

#[derive(Copy, Clone, Debug)]
pub struct Quat {
    pub w: f32,
    pub x: f32,
    pub y: f32,
    pub z: f32,
}

impl Default for Quat {
    fn default() -> Self {
        Self::identity()
    }
}

impl Quat {
    pub fn identity() -> Self {
        Self { w: 1.0, x: 0.0, y: 0.0, z: 0.0 }
    }
    pub fn from_xyzw(a: [f32; 4]) -> Self {
        Self { w: a[3], x: a[0], y: a[1], z: a[2] }
    }
    pub fn from_wxyz(a: [f32; 4]) -> Self {
        Self { w: a[0], x: a[1], y: a[2], z: a[3] }
    }
    pub fn to_xyzw(self) -> [f32; 4] {
        [self.x, self.y, self.z, self.w]
    }
    pub fn to_wxyz(self) -> [f32; 4] {
        [self.w, self.x, self.y, self.z]
    }
    pub fn normalized(self) -> Self {
        let l = (self.w * self.w + self.x * self.x + self.y * self.y + self.z * self.z).sqrt();
        if l > 1e-8 {
            Self { w: self.w / l, x: self.x / l, y: self.y / l, z: self.z / l }
        } else {
            Self::identity()
        }
    }
    pub fn conj(self) -> Self {
        Self { w: self.w, x: -self.x, y: -self.y, z: -self.z }
    }
    pub fn mul(self, o: Quat) -> Self {
        Self {
            w: self.w * o.w - self.x * o.x - self.y * o.y - self.z * o.z,
            x: self.w * o.x + self.x * o.w + self.y * o.z - self.z * o.y,
            y: self.w * o.y - self.x * o.z + self.y * o.w + self.z * o.x,
            z: self.w * o.z + self.x * o.y - self.y * o.x + self.z * o.w,
        }
    }
    /// Rotaciona vetor pelo quaternion (q * v * q^-1).
    pub fn rotate(self, v: Vec3) -> Vec3 {
        let qv = Quat { w: 0.0, x: v.0[0], y: v.0[1], z: v.0[2] };
        let r = self.normalized().mul(qv).mul(self.normalized().conj());
        Vec3([r.x, r.y, r.z])
    }
}

/// One Euro Filter 1D (Casiez et al., CHI 2012).
#[derive(Copy, Clone, Debug)]
pub struct OneEuro {
    min_cutoff: f32,
    beta: f32,
    d_cutoff: f32,
    x_prev: Option<f32>,
    dx_prev: f32,
    t_prev: Option<f32>,
}

impl OneEuro {
    pub fn new(min_cutoff: f32, beta: f32, d_cutoff: f32) -> Self {
        Self { min_cutoff, beta, d_cutoff, x_prev: None, dx_prev: 0.0, t_prev: None }
    }

    fn alpha(cutoff: f32, dt: f32) -> f32 {
        let tau = 1.0 / (2.0 * std::f32::consts::PI * cutoff);
        1.0 / (1.0 + tau / dt.max(1e-5))
    }

    pub fn filter(&mut self, x: f32, t: f32) -> f32 {
        let dt = match self.t_prev {
            Some(tp) => (t - tp).max(1e-4),
            None => 1.0 / 60.0,
        };
        self.t_prev = Some(t);
        let dx = match self.x_prev {
            Some(xp) => (x - xp) / dt,
            None => 0.0,
        };
        let ad = Self::alpha(self.d_cutoff, dt);
        let dx_hat = ad * dx + (1.0 - ad) * self.dx_prev;
        let cutoff = self.min_cutoff + self.beta * dx_hat.abs();
        let a = Self::alpha(cutoff, dt);
        let x_hat = match self.x_prev {
            Some(xp) => a * x + (1.0 - a) * xp,
            None => x,
        };
        self.x_prev = Some(x_hat);
        self.dx_prev = dx_hat;
        x_hat
    }
}

#[derive(Copy, Clone, Debug)]
pub struct OneEuroVec3 {
    filters: [OneEuro; 3],
}

impl OneEuroVec3 {
    pub fn new(min_cutoff: f32, beta: f32) -> Self {
        Self { filters: [OneEuro::new(min_cutoff, beta, 1.0); 3] }
    }
    pub fn filter(&mut self, v: Vec3, t: f32) -> Vec3 {
        Vec3([
            self.filters[0].filter(v.0[0], t),
            self.filters[1].filter(v.0[1], t),
            self.filters[2].filter(v.0[2], t),
        ])
    }
}

/// AHRS complementar estilo Mahony (6 eixos: accel + gyro).
/// Convencao: em repouso o acelerometro mede +1g em +Y (mundo Y para cima).
#[derive(Copy, Clone, Debug)]
pub struct Ahrs {
    pub q: Quat,
    kp: f32,
}

impl Ahrs {
    pub fn new(kp: f32) -> Self {
        Self { q: Quat::identity(), kp }
    }

    pub fn update(&mut self, acc: Vec3, gyro: Vec3, dt: f32) {
        if dt <= 0.0 || dt > 0.2 {
            return;
        }
        let a = acc.normalized();
        // Direcao esperada da "gravidade para cima" no frame do sensor.
        let v = self.q.rotate(Vec3::new(0.0, 1.0, 0.0));
        let e = a.cross(v);
        let gyro_corr = Vec3([
            gyro.0[0] + self.kp * e.0[0],
            gyro.0[1] + self.kp * e.0[1],
            gyro.0[2] + self.kp * e.0[2],
        ]);
        let dq = Quat { w: 0.0, x: gyro_corr.0[0], y: gyro_corr.0[1], z: gyro_corr.0[2] };
        let qdot = self.q.mul(dq);
        let half = 0.5 * dt;
        self.q = Quat {
            w: self.q.w + qdot.w * half,
            x: self.q.x + qdot.x * half,
            y: self.q.y + qdot.y * half,
            z: self.q.z + qdot.z * half,
        }
        .normalized();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_euro_first_sample_passthrough() {
        let mut f = OneEuro::new(1.2, 0.04, 1.0);
        assert!((f.filter(3.0, 0.0) - 3.0).abs() < 1e-6);
    }

    #[test]
    fn one_euro_smooths_jitter() {
        let mut f = OneEuro::new(1.0, 0.0, 1.0);
        let mut out = 0.0;
        for i in 0..120 {
            let x = if i % 2 == 0 { 1.0 } else { -1.0 };
            out = f.filter(x, i as f32 / 60.0);
        }
        // Sinal alternando rapido em 60Hz e' bem atenuado por cutoff 1Hz.
        assert!(out.abs() < 0.5, "out={out}");
    }

    #[test]
    fn ahrs_stationary_keeps_identity() {
        let mut ahrs = Ahrs::new(0.5);
        for _ in 0..600 {
            ahrs.update(Vec3::new(0.0, 1.0, 0.0), Vec3::new(0.0, 0.0, 0.0), 1.0 / 200.0);
        }
        assert!((ahrs.q.w.abs() - 1.0).abs() < 1e-3);
        assert!(ahrs.q.x.abs() < 1e-3 && ahrs.q.y.abs() < 1e-3 && ahrs.q.z.abs() < 1e-3);
    }

    #[test]
    fn quat_rotate_scalar_multiplication() {
        // 90 graus em torno de Z: (1,0,0) -> (0,1,0)
        let s = (std::f32::consts::FRAC_PI_4).sin();
        let q = Quat { w: s, x: 0.0, y: 0.0, z: s };
        let r = q.rotate(Vec3::new(1.0, 0.0, 0.0));
        assert!((r.0[0]).abs() < 1e-3 && (r.0[1] - 1.0).abs() < 1e-3);
    }
}
