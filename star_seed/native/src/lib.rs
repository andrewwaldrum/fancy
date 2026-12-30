//! star_core: star_seed's hot geometry, natively.
//!
//! The honeycomb's solids (which piece a point is in, under the marks) and
//! how bodies move between them (room, footing, falling, climbing,
//! walking), as plain C functions for Python's ctypes (star_seed/native.py).
//! It's a port of fractal.py's and motion.py's arithmetic, operation for
//! operation, so it gives the same answers to the last bit: every peer
//! must agree, whichever it runs. The tests in tests/test_native.py check
//! it against the Python on many points and worlds.
//!
//! What it doesn't know it asks: a level-0 cell's generated material comes
//! from Python (world.base_material), once, through a callback, and is
//! kept. The marks ("split"/"gone" by cell) are mirrored from a state's
//! dict, and told of each change (native.py keeps them in step).

use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};

// region cells

pub const TET: u8 = 0;
pub const OCT: u8 = 1;
pub const PYR: u8 = 2;
pub const INV: u8 = 3;
pub const MAX_LEVEL: u8 = 2;
pub const AIR: i8 = 0;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct Cell {
    pub kind: u8,
    pub level: u8,
    pub x: i64,
    pub y: i64,
    pub z: i64,
}

impl Cell {
    fn new(kind: u8, level: u8, x: i64, y: i64, z: i64) -> Cell {
        Cell { kind, level, x, y, z }
    }

    /// A key for the marks: 2 bits kind, 2 bits level, 20 bits a coordinate.
    fn id(&self) -> u64 {
        let c = |v: i64| ((v + (1 << 19)) as u64) & 0xFFFFF;
        (self.kind as u64) | (self.level as u64) << 2 | c(self.x) << 4 | c(self.y) << 24 | c(self.z) << 44
    }
}

fn is_even(x: i64, y: i64, z: i64) -> bool {
    (x + y + z).rem_euclid(2) == 0
}

/// What's at the octahedron at a centre, on one side: the whole octahedron,
/// or the half pyramid on that side if it lies on a level-0 plane.
fn oct_piece(level: u8, x: i64, y: i64, z: i64, upper: bool) -> Cell {
    if y.rem_euclid(1 << level) == 0 {
        Cell::new(if upper { PYR } else { INV }, level, x, y, z)
    } else {
        Cell::new(OCT, level, x, y, z)
    }
}

/// The coarser cell a cell is part of (honeycomb.parent_of).
pub fn parent_of(cell: Cell) -> Cell {
    let level = cell.level - 1;
    let p = [cell.x, cell.y, cell.z];
    if cell.kind == TET {
        let cube = p.map(|c| c.div_euclid(2));
        let corner = p.map(|c| c.rem_euclid(2));
        let coarse = [cube[0] + corner[0], cube[1] + corner[1], cube[2] + corner[2]];
        if is_even(coarse[0], coarse[1], coarse[2]) {
            return Cell::new(TET, level, cube[0], cube[1], cube[2]);
        }
        return oct_piece(level, coarse[0], coarse[1], coarse[2], cell.y == 2 * coarse[1]);
    }
    let odd: Vec<usize> = (0..3).filter(|&i| p[i].rem_euclid(2) != 0).collect();
    if cell.kind == OCT && odd.len() == 3 {
        let c = p.map(|v| (v - 1).div_euclid(2));
        return Cell::new(TET, level, c[0], c[1], c[2]);
    }
    let axis = odd[0];
    for sign in [-1, 1] {
        let mut centre = p;
        centre[axis] += sign;
        let coarse = centre.map(|c| c.div_euclid(2));
        if is_even(coarse[0], coarse[1], coarse[2]) {
            continue;
        }
        if cell.kind == PYR || cell.kind == INV {
            return Cell::new(cell.kind, level, coarse[0], coarse[1], coarse[2]);
        }
        return oct_piece(level, coarse[0], coarse[1], coarse[2], cell.y > 2 * coarse[1]);
    }
    unreachable!("a cell has a parent")
}

/// The cell's ancestors and itself, the level-0 one first.
fn lineage_of(cell: Cell) -> ([Cell; 3], usize) {
    let mut line = [cell; 3];
    let count = cell.level as usize + 1;
    let mut at = cell;
    for i in (0..count - 1).rev() {
        at = parent_of(at);
        line[i] = at;
    }
    line[count - 1] = cell;
    (line, count)
}

const CUBE_CORNERS: [[i64; 3]; 8] = [
    [0, 0, 0],
    [0, 0, 1],
    [0, 1, 0],
    [0, 1, 1],
    [1, 0, 0],
    [1, 0, 1],
    [1, 1, 0],
    [1, 1, 1],
];

/// The level-`level` cell a point is in (fractal.cell_at).
pub fn cell_at(point: [f64; 3], level: u8) -> Cell {
    let scale = (1i64 << level) as f64;
    let (sx, sy, sz) = (point[0] * scale, point[1] * scale, point[2] * scale);
    let (x, y, z) = (sx.floor() as i64, sy.floor() as i64, sz.floor() as i64);
    let parity = (x + y + z) & 1;
    for [dx, dy, dz] in CUBE_CORNERS {
        if (parity + dx + dy + dz) % 2 == 0 {
            continue;
        }
        let (ox, oy, oz) = (x + dx, y + dy, z + dz);
        if (sx - ox as f64).abs() + (sy - oy as f64).abs() + (sz - oz as f64).abs() < 1.0 {
            if oy.rem_euclid(1 << level) == 0 {
                return Cell::new(if sy >= oy as f64 { PYR } else { INV }, level, ox, oy, oz);
            }
            return Cell::new(OCT, level, ox, oy, oz);
        }
    }
    Cell::new(TET, level, x, y, z)
}

// endregion
// region materials and marks

#[derive(Default)]
pub struct FxHasher(u64);

impl Hasher for FxHasher {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for b in bytes {
            self.write_u64(*b as u64);
        }
    }
    fn write_u64(&mut self, v: u64) {
        self.0 = (self.0.rotate_left(5) ^ v).wrapping_mul(0x51_7c_c1_b7_27_22_0a_95);
    }
}

type Fast = BuildHasherDefault<FxHasher>;

pub type Fetch = extern "C" fn(kind: i32, x: i64, y: i64, z: i64) -> i32;

const MARGIN: i64 = 2;
const UNKNOWN: i8 = -1;
const COLUMNS: i64 = 16;

type ChunkKey = (i64, i64);

/// A world's level-0 materials, as they're asked for: a block of them per
/// chunk of columns (and a little above and below the world), and a map of
/// any further up or down. The world has no edge across, so chunks are
/// made as they're first asked of.
pub struct World {
    layers: i64,
    chunks: HashMap<ChunkKey, Box<[i8]>, Fast>,
    /// The block last asked of: its key, and its first material.
    last: Option<(ChunkKey, *mut i8)>,
    outside: HashMap<Cell, i8, Fast>,
    fetch: Option<Fetch>,
    probes: Vec<[f64; 3]>,
    feet: Vec<[f64; 2]>,
}

impl World {
    pub fn new(height: i64, fetch: Option<Fetch>) -> World {
        let layers = height + 2 * MARGIN + 1;
        World { layers, chunks: HashMap::default(), last: None, outside: HashMap::default(), fetch, probes: vec![], feet: vec![] }
    }

    /// Where a cell's material is kept in its chunk's block (None: above or below the blocks).
    fn slot(&mut self, root: Cell) -> Option<*mut i8> {
        let y = root.y + MARGIN;
        if y < 0 || y >= self.layers {
            return None;
        }
        let key = (root.x.div_euclid(COLUMNS), root.z.div_euclid(COLUMNS));
        let (x, z) = (root.x.rem_euclid(COLUMNS), root.z.rem_euclid(COLUMNS));
        let index = (((root.kind as i64 * COLUMNS + x) * self.layers + y) * COLUMNS + z) as usize;
        let first = match self.last {
            Some((k, first)) if k == key => first,
            _ => {
                let size = (4 * COLUMNS * COLUMNS * self.layers) as usize;
                let block = self.chunks.entry(key).or_insert_with(|| vec![UNKNOWN; size].into_boxed_slice());
                let first = block.as_mut_ptr();
                self.last = Some((key, first));
                first
            }
        };
        // SAFETY: a block is a boxed slice, never dropped or resized while the world lives, so
        // its buffer stays put when the map moves its Boxes; `index` is inside it (x and z are
        // under COLUMNS, y under layers, kind under 4).
        Some(unsafe { first.add(index) })
    }

    fn ask(&self, root: Cell) -> i8 {
        match self.fetch {
            Some(fetch) => fetch(root.kind as i32, root.x, root.y, root.z) as i8,
            None => AIR,
        }
    }

    /// A level-0 cell's material: kept, or asked once.
    pub fn material(&mut self, root: Cell) -> i8 {
        if let Some(at) = self.slot(root) {
            // SAFETY: see slot. The fetch is Python's, which never calls back into this world.
            unsafe {
                if *at == UNKNOWN {
                    *at = self.ask(root);
                }
                return *at;
            }
        }
        if let Some(&m) = self.outside.get(&root) {
            return m;
        }
        let m = self.ask(root);
        self.outside.insert(root, m);
        m
    }

    pub fn set_material(&mut self, root: Cell, material: i8) {
        match self.slot(root) {
            // SAFETY: see slot.
            Some(at) => unsafe { *at = material },
            None => {
                self.outside.insert(root, material);
            }
        }
    }
}

pub const SPLIT: u8 = 1;
pub const GONE: u8 = 2;

pub struct Marks {
    map: HashMap<u64, u8, Fast>,
}

impl Marks {
    pub fn new() -> Marks {
        Marks { map: HashMap::default() }
    }

    pub fn set(&mut self, cell: Cell, mark: u8) {
        self.map.insert(cell.id(), mark);
    }

    fn get(&self, cell: Cell) -> u8 {
        *self.map.get(&cell.id()).unwrap_or(&0)
    }
}

/// A cell from its key ("T0:3,4,5").
pub fn cell_of_key(key: &str) -> Option<Cell> {
    let (head, coords) = key.split_once(':')?;
    let mut chars = head.chars();
    let kind = match chars.next()? {
        'T' => TET,
        'O' => OCT,
        'P' => PYR,
        'V' => INV,
        _ => return None,
    };
    let level: u8 = chars.as_str().parse().ok()?;
    let mut parts = coords.split(',').map(|c| c.parse::<i64>());
    let (x, y, z) = (parts.next()?.ok()?, parts.next()?.ok()?, parts.next()?.ok()?);
    if parts.next().is_some() || level > MAX_LEVEL {
        return None;
    }
    Some(Cell::new(kind, level, x, y, z))
}

pub fn mark_of_text(text: &str) -> Option<u8> {
    match text {
        "split" => Some(SPLIT),
        "gone" => Some(GONE),
        _ => None,
    }
}

// endregion
// region solids

pub const EMPTY: u8 = 0;
pub const LEAF: u8 = 1;
pub const INSIDE: u8 = 2;
pub const SPLIT_CELL: u8 = 3;

/// Whether a cell is solid, whole, broken, or empty (fractal.presence_of).
pub fn presence_of(world: &mut World, marks: &Marks, cell: Cell) -> u8 {
    let (line, count) = lineage_of(cell);
    if world.material(line[0]) == AIR {
        return EMPTY;
    }
    if marks.map.is_empty() {
        return if cell.level == 0 { LEAF } else { INSIDE };
    }
    for (i, &at) in line[..count].iter().enumerate() {
        let mark = marks.get(at);
        if mark == GONE {
            return EMPTY;
        }
        if i == count - 1 {
            return if mark == SPLIT { SPLIT_CELL } else { LEAF };
        }
        if mark != SPLIT {
            return INSIDE;
        }
    }
    unreachable!()
}

/// The solid piece a point is in (fractal.solid_leaf_at).
pub fn leaf_at(world: &mut World, marks: &Marks, point: [f64; 3]) -> Option<Cell> {
    for level in 0..=MAX_LEVEL {
        let cell = cell_at(point, level);
        match presence_of(world, marks, cell) {
            EMPTY => return None,
            LEAF => return Some(cell),
            _ => {}
        }
    }
    None
}

// endregion
// region bodies

/// A box: low corner and high corner (motion.Box).
pub type Box3 = [f64; 6];

pub struct Motion {
    pub support: f64,
    pub fall: f64,
    pub lifts: Vec<f64>,
}

pub struct Scene<'a> {
    pub world: &'a mut World,
    pub marks: &'a Marks,
    pub boxes: &'a [Box3],
    pub motion: &'a Motion,
}

fn quantize(p: [f64; 3]) -> [f64; 3] {
    p.map(|c| (c * 64.0).round_ties_even() / 64.0)
}

fn in_box(p: [f64; 3], b: &Box3, margin: f64) -> bool {
    b[0] - margin < p[0]
        && p[0] < b[3] + margin
        && b[1] - margin < p[1]
        && p[1] < b[4] + margin
        && b[2] - margin < p[2]
        && p[2] < b[5] + margin
}

impl Scene<'_> {
    /// Room for a body (motion.is_free).
    pub fn is_free(&mut self, p: [f64; 3], radius: f64, top: f64) -> bool {
        let (x, y, z) = (p[0], p[1], p[2]);
        if !(radius <= y && y <= top - radius) {
            return false;
        }
        if self.boxes.iter().any(|b| in_box(p, b, radius)) {
            return false;
        }
        for i in 0..self.world.probes.len() {
            let [dx, dy, dz] = self.world.probes[i];
            let probe = [x + dx * radius, y + dy * radius, z + dz * radius];
            if leaf_at(self.world, self.marks, probe).is_some() {
                return false;
            }
        }
        true
    }

    /// Whether something holds a bot up (motion.is_supported).
    pub fn is_supported(&mut self, p: [f64; 3], radius: f64) -> bool {
        let support = self.motion.support;
        if !self.is_free([p[0], p[1] - support, p[2]], radius, f64::INFINITY) {
            return true;
        }
        let foot_y = p[1] - radius - support;
        for i in 0..self.world.feet.len() {
            let [fx, fz] = self.world.feet[i];
            let foot = [p[0] + fx * radius, foot_y, p[2] + fz * radius];
            if leaf_at(self.world, self.marks, foot).is_some() {
                return true;
            }
            if self.boxes.iter().any(|b| in_box(foot, b, 0.0)) {
                return true;
            }
        }
        false
    }

    /// The lowest free spot straight under (motion.drop).
    pub fn drop(&mut self, here: [f64; 3], radius: f64, top: f64, depth: f64) -> [f64; 3] {
        let [x, y, z] = here;
        let low = quantize([x, y - depth, z]);
        if self.is_free(low, radius, top) {
            return low;
        }
        let (mut free_y, mut blocked_y) = (y, low[1]);
        while free_y - blocked_y > 1.0 / 64.0 {
            let middle = quantize([x, (free_y + blocked_y) / 2.0, z])[1];
            if middle == free_y || middle == blocked_y {
                break;
            }
            if self.is_free([x, middle, z], radius, top) {
                free_y = middle;
            } else {
                blocked_y = middle;
            }
        }
        [x, free_y, z]
    }

    /// Where a bot held up by nothing falls to in a step (motion.landing).
    pub fn landing(&mut self, here: [f64; 3], radius: f64, top: f64) -> Option<[f64; 3]> {
        if self.is_supported(here, radius) {
            return None;
        }
        let fallen = self.drop(here, radius, top, self.motion.fall);
        if fallen[1] < here[1] {
            Some(fallen)
        } else {
            None
        }
    }

    /// Up onto what blocks a step (motion.climb).
    pub fn climb(&mut self, point: [f64; 3], moved: [f64; 3], radius: f64, top: f64) -> Option<[f64; 3]> {
        for i in 0..self.motion.lifts.len() {
            let lift = self.motion.lifts[i];
            let raised = quantize([point[0], point[1] + lift, point[2]]);
            let lifted = quantize([moved[0], moved[1] + lift, moved[2]]);
            if !(self.is_free(raised, radius, top) && self.is_free(lifted, radius, top)) {
                continue;
            }
            let landed = self.drop(lifted, radius, top, lift);
            if landed[1] > point[1] && self.is_supported(landed, radius) {
                return Some(landed);
            }
        }
        None
    }

    /// Where a walking step ends (motion.walk).
    pub fn walk(&mut self, here: [f64; 3], delta: [f64; 2], radius: f64, top: f64) -> [f64; 3] {
        let mut point = quantize(here);
        if let Some(fallen) = self.landing(point, radius, top) {
            return fallen;
        }
        let mut climbed = false;
        // the longer axis first; x first on a tie (a stable sort)
        let axes = if delta[1].abs() > delta[0].abs() { [(2, delta[1]), (0, delta[0])] } else { [(0, delta[0]), (2, delta[1])] };
        for (axis, d) in axes {
            if d == 0.0 {
                continue;
            }
            let mut trial = point;
            trial[axis] += d;
            let moved = quantize(trial);
            if self.is_free(moved, radius, top) {
                point = moved;
                if !self.is_supported(moved, radius) {
                    break;
                }
            } else if !climbed {
                if let Some(up) = self.climb(point, moved, radius, top) {
                    point = up;
                    climbed = true;
                }
            }
        }
        point
    }
}

// endregion
// region the C interface

unsafe fn slice<'a, T>(ptr: *const T, count: usize) -> &'a [T] {
    if count == 0 || ptr.is_null() {
        &[]
    } else {
        std::slice::from_raw_parts(ptr, count)
    }
}

fn write_cell(out: *mut i64, cell: Cell) {
    unsafe {
        *out = cell.kind as i64;
        *out.add(1) = cell.level as i64;
        *out.add(2) = cell.x;
        *out.add(3) = cell.y;
        *out.add(4) = cell.z;
    }
}

/// A world `height` high (and no edge across), asking `fetch` for materials;
/// with the probes (x, y, z per probe) and feet (x, z per foot) of motion.py.
#[no_mangle]
pub unsafe extern "C" fn sc_world_new(
    height: i64,
    fetch: Option<Fetch>,
    probes: *const f64,
    probe_count: usize,
    feet: *const f64,
    foot_count: usize,
) -> *mut World {
    let mut world = World::new(height, fetch);
    world.probes = slice(probes, probe_count * 3).chunks(3).map(|c| [c[0], c[1], c[2]]).collect();
    world.feet = slice(feet, foot_count * 2).chunks(2).map(|c| [c[0], c[1]]).collect();
    Box::into_raw(Box::new(world))
}

#[no_mangle]
pub unsafe extern "C" fn sc_world_free(world: *mut World) {
    if !world.is_null() {
        drop(Box::from_raw(world));
    }
}

/// Marks from a dict's keys and values, each joined by newlines; null if
/// one's malformed.
#[no_mangle]
pub unsafe extern "C" fn sc_marks_new(keys: *const u8, keys_len: usize, values: *const u8, values_len: usize) -> *mut Marks {
    let (Ok(keys), Ok(values)) =
        (std::str::from_utf8(slice(keys, keys_len)), std::str::from_utf8(slice(values, values_len)))
    else {
        return std::ptr::null_mut();
    };
    let mut marks = Marks::new();
    if !keys.is_empty() {
        let mut values = values.split('\n');
        for key in keys.split('\n') {
            let (Some(cell), Some(mark)) = (cell_of_key(key), values.next().and_then(mark_of_text)) else {
                return std::ptr::null_mut();
            };
            marks.set(cell, mark);
        }
        if values.next().is_some() {
            return std::ptr::null_mut();
        }
    }
    Box::into_raw(Box::new(marks))
}

#[no_mangle]
pub unsafe extern "C" fn sc_marks_set(marks: *mut Marks, kind: i64, level: i64, x: i64, y: i64, z: i64, mark: i64) {
    (*marks).set(Cell::new(kind as u8, level as u8, x, y, z), mark as u8);
}

#[no_mangle]
pub unsafe extern "C" fn sc_marks_free(marks: *mut Marks) {
    if !marks.is_null() {
        drop(Box::from_raw(marks));
    }
}

/// The level-`level` cell a point is in, into out[5]: kind, level, x, y, z.
#[no_mangle]
pub unsafe extern "C" fn sc_cell_at(x: f64, y: f64, z: f64, level: i64, out: *mut i64) {
    write_cell(out, cell_at([x, y, z], level as u8));
}

/// A cell's presence (EMPTY, LEAF, INSIDE, SPLIT_CELL).
#[no_mangle]
pub unsafe extern "C" fn sc_presence(world: *mut World, marks: *const Marks, kind: i64, level: i64, x: i64, y: i64, z: i64) -> i64 {
    presence_of(&mut *world, &*marks, Cell::new(kind as u8, level as u8, x, y, z)) as i64
}

/// The solid piece at a point into out[5]; 1 if there's one, 0 in air.
#[no_mangle]
pub unsafe extern "C" fn sc_leaf_at(world: *mut World, marks: *const Marks, x: f64, y: f64, z: f64, out: *mut i64) -> i64 {
    match leaf_at(&mut *world, &*marks, [x, y, z]) {
        Some(cell) => {
            write_cell(out, cell);
            1
        }
        None => 0,
    }
}

/// The solid pieces at a cube's sample points (paths.cube_solids), into
/// out (5 a piece, in order, without the air); how many.
#[no_mangle]
pub unsafe extern "C" fn sc_cube_solids(
    world: *mut World,
    marks: *const Marks,
    x: i64,
    y: i64,
    z: i64,
    samples: *const f64,
    sample_count: usize,
    out: *mut i64,
) -> i64 {
    let mut found = 0;
    for s in slice(samples, sample_count * 3).chunks(3) {
        let point = [x as f64 + s[0], y as f64 + s[1], z as f64 + s[2]];
        if let Some(cell) = leaf_at(&mut *world, &*marks, point) {
            write_cell(out.add(found * 5), cell);
            found += 1;
        }
    }
    found as i64
}

/// The motion asked of a body, with what it's among: the marks, the boxes
/// (6 a box), and motion's numbers (support, fall, and the lifts).
#[repr(C)]
pub struct Ask {
    pub world: *mut World,
    pub marks: *const Marks,
    pub boxes: *const f64,
    pub box_count: usize,
    pub support: f64,
    pub fall: f64,
    pub lifts: *const f64,
    pub lift_count: usize,
}

unsafe fn with_scene<R>(ask: *const Ask, act: impl FnOnce(&mut Scene) -> R) -> R {
    let ask = &*ask;
    let boxes: Vec<Box3> =
        slice(ask.boxes, ask.box_count * 6).chunks(6).map(|c| [c[0], c[1], c[2], c[3], c[4], c[5]]).collect();
    let motion = Motion { support: ask.support, fall: ask.fall, lifts: slice(ask.lifts, ask.lift_count).to_vec() };
    let mut scene = Scene { world: &mut *ask.world, marks: &*ask.marks, boxes: &boxes, motion: &motion };
    act(&mut scene)
}

fn write_point(out: *mut f64, p: [f64; 3]) {
    unsafe {
        *out = p[0];
        *out.add(1) = p[1];
        *out.add(2) = p[2];
    }
}

#[no_mangle]
pub unsafe extern "C" fn sc_is_free(ask: *const Ask, x: f64, y: f64, z: f64, radius: f64, top: f64) -> i64 {
    with_scene(ask, |s| s.is_free([x, y, z], radius, top)) as i64
}

#[no_mangle]
pub unsafe extern "C" fn sc_is_supported(ask: *const Ask, x: f64, y: f64, z: f64, radius: f64) -> i64 {
    with_scene(ask, |s| s.is_supported([x, y, z], radius)) as i64
}

#[no_mangle]
pub unsafe extern "C" fn sc_drop(ask: *const Ask, x: f64, y: f64, z: f64, radius: f64, top: f64, depth: f64, out: *mut f64) {
    write_point(out, with_scene(ask, |s| s.drop([x, y, z], radius, top, depth)));
}

/// 1 and the landing into out, or 0 if it doesn't fall.
#[no_mangle]
pub unsafe extern "C" fn sc_landing(ask: *const Ask, x: f64, y: f64, z: f64, radius: f64, top: f64, out: *mut f64) -> i64 {
    match with_scene(ask, |s| s.landing([x, y, z], radius, top)) {
        Some(p) => {
            write_point(out, p);
            1
        }
        None => 0,
    }
}

/// 1 and where it climbs to into out, or 0 if it can't.
#[no_mangle]
pub unsafe extern "C" fn sc_climb(
    ask: *const Ask,
    point: *const f64,
    moved: *const f64,
    radius: f64,
    top: f64,
    out: *mut f64,
) -> i64 {
    let (p, m) = (slice(point, 3), slice(moved, 3));
    match with_scene(ask, |s| s.climb([p[0], p[1], p[2]], [m[0], m[1], m[2]], radius, top)) {
        Some(up) => {
            write_point(out, up);
            1
        }
        None => 0,
    }
}

#[no_mangle]
pub unsafe extern "C" fn sc_walk(ask: *const Ask, x: f64, y: f64, z: f64, dx: f64, dz: f64, radius: f64, top: f64, out: *mut f64) {
    write_point(out, with_scene(ask, |s| s.walk([x, y, z], [dx, dz], radius, top)));
}

// endregion

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_point_in_a_cube_middle_is_in_an_octahedron_or_its_tetrahedron() {
        assert_eq!(cell_at([0.5, 0.5, 0.5], 0).kind, TET);
        assert_eq!(cell_at([1.0, 0.1, 0.05], 0), Cell::new(PYR, 0, 1, 0, 0));
        assert_eq!(cell_at([1.0, -0.1, 0.05], 0), Cell::new(INV, 0, 1, 0, 0));
    }

    #[test]
    fn every_cells_lineage_ends_at_level_zero() {
        for level in 1..=MAX_LEVEL {
            for i in 0..500 {
                let p = [(i * 37 % 101) as f64 / 7.3, (i * 53 % 97) as f64 / 9.1, (i * 71 % 89) as f64 / 5.7];
                let cell = cell_at(p, level);
                let (line, count) = lineage_of(cell);
                assert_eq!(line[0].level, 0);
                assert_eq!(line[count - 1], cell);
                // the point's in each of its ancestors' cells, at their levels
                for (l, at) in line[..count].iter().enumerate() {
                    assert_eq!(*at, cell_at(p, l as u8), "{p:?} at level {l}");
                }
            }
        }
    }

    #[test]
    fn keys_parse_and_bad_ones_dont() {
        assert_eq!(cell_of_key("T0:3,4,5"), Some(Cell::new(TET, 0, 3, 4, 5)));
        assert_eq!(cell_of_key("V2:-1,0,7"), Some(Cell::new(INV, 2, -1, 0, 7)));
        for bad in ["", "T0", "X0:1,2,3", "T9:1,2,3", "T0:1,2", "T0:1,2,3,4", "T0:a,2,3"] {
            assert_eq!(cell_of_key(bad), None, "{bad}");
        }
    }

    #[test]
    fn ids_differ_for_neighbours() {
        let a = Cell::new(TET, 0, 1, 2, 3);
        for b in [Cell::new(TET, 0, 1, 2, 4), Cell::new(OCT, 0, 1, 2, 3), Cell::new(TET, 1, 1, 2, 3), Cell::new(TET, 0, -1, 2, 3)] {
            assert_ne!(a.id(), b.id());
        }
    }
}
