# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

"""Rendered viewport shading: the 3D viewport rendered by Bicycles, fur
included, as Blender's Cycles renders its viewport.

The scene is synced on Blender's UI thread, built by the module in a thread of
its own (the groom files are read and bound there, the GIL released, so the UI
keeps running) and rendered by an interactive Bicycles session. Moving the view
keeps the session and its scene: only the camera and the size change, and
sampling starts again. Edits to materials, the world and lights change the
session's scene in place (update), the fur and the BVHs kept, as Blender's
Cycles syncs only what changed, lights added, removed, hidden, shown, renamed
or of another type too; objects moved, and their own settings (Object Info
colour, pass index, visibility, holdout and the rest), change in place too
(move), furs following their skins. Any other change to the scene (an edit to an
object's mesh or materials, a Fur object's settings, a frame change, a
setting) syncs and builds the scene again. The session lives in a
ViewportState, never in the render engine itself, so Blender can free the
engine whenever it wants; freeing it stops the session.

A test groom (.balb) binds to its skin's rest pose, the skin at the groom's bind
frame. A viewport cannot change frames while it syncs, so the rest pose is read
between redraws (read_rests): the scene goes to the bind frame and back, once
per skin and bind frame."""

import atexit
import functools
import math
import threading
import time

import bpy
import numpy as np

from . import sync

# Blender's DEFAULT_SENSOR_WIDTH: the sensor of a viewport that does not look
# through a camera.
VIEW_SENSOR = 36.0

# Data blocks whose updates change what the viewport renders. Cameras are left
# out: the view is read at every redraw.
_SCENE_TYPES = tuple(getattr(bpy.types, n) for n in (
    "Object", "Mesh", "Curve", "Curves", "PointCloud", "Volume", "Material", "NodeTree", "Light", "World",
    "Image", "Collection", "Key", "Armature", "Lattice", "MetaBall", "Texture") if hasattr(bpy.types, n))

# Every state still running, so Blender quitting or the addon going stops them.
_STATES = set()


def _viewplane(half, horizontal, width, height, zoom, shift, offset):
    """Viewplane in the module's units (as sync.camera_viewplane) of a view
    `width` by `height` pixels, as Blender's Cycles makes it for its viewport:
    the size times `zoom`, then the camera's shift and the camera view's
    offset."""
    fx, fy = (1.0, height / width) if horizontal else (width / height, 1.0)
    hx, hy = half * zoom * fx, half * zoom * fy
    dx = 2.0 * half * shift[0] + 4.0 * half * offset[0] * fx
    dy = 2.0 * half * shift[1] + 4.0 * half * offset[1] * fy
    return np.array([-hx + dx, hx + dx, -hy + dy, hy + dy], dtype=np.float32)


def view_camera(context, depsgraph):
    """The viewport's camera, width and height, as scene_description takes
    them (its `view`). Raises SyncError for a view Bicycles cannot render."""
    region, rv3d, v3d = context.region, context.region_data, context.space_data
    width, height = max(1, int(region.width)), max(1, int(region.height))
    matrix = rv3d.view_matrix.inverted()
    if rv3d.view_perspective == 'CAMERA':
        # Looking through the camera: its lens, sensor and shift, with the
        # view's zoom and offset (Blender's "magic zoom formula").
        ob = v3d.camera if v3d.use_local_camera and v3d.camera is not None else depsgraph.scene.camera
        if ob is None:
            raise sync.SyncError("the scene has no camera")
        cam = ob.evaluated_get(depsgraph).data
        f = math.sqrt(2.0) + rv3d.view_camera_zoom / 50.0
        zoom = 4.0 / (f * f)
        offset = tuple(rv3d.view_camera_offset)
        fit = cam.sensor_fit
        horizontal = (width > height) if fit == 'AUTO' else (fit == 'HORIZONTAL')
        if cam.type == 'ORTHO':
            kind, half = 'ORTHO', 0.5 * cam.ortho_scale
        elif cam.type == 'PERSP':
            sensor = cam.sensor_height if fit == 'VERTICAL' else cam.sensor_width
            kind, half = 'PERSP', 0.5 * sensor / max(cam.lens, 1e-6)
        else:
            raise sync.SyncError("Bicycles renders perspective and orthographic cameras only")
        shift = (cam.shift_x, cam.shift_y)
        clip = (float(cam.clip_start), float(cam.clip_end))
    else:
        zoom, shift, offset, horizontal = 2.0, (0.0, 0.0), (0.0, 0.0), width > height
        lens = max(v3d.lens, 1e-6)
        if rv3d.view_perspective == 'ORTHO':
            # As Blender: half the far clip in front of the view and as much
            # behind it.
            kind, half = 'ORTHO', 0.5 * rv3d.view_distance * VIEW_SENSOR / lens
            clip = (-0.5 * float(v3d.clip_end), 0.5 * float(v3d.clip_end))
        else:
            kind, half = 'PERSP', 0.5 * VIEW_SENSOR / lens
            clip = (float(v3d.clip_start), float(v3d.clip_end))
    return {"width": width, "height": height,
            "camera": {"matrices": sync.matrix16(matrix), "type": kind,
                       "viewplane": _viewplane(half, horizontal, width, height, zoom, shift, offset),
                       "clip_start": clip[0], "clip_end": clip[1]}}


def view_key(view):
    c = view["camera"]
    return (view["width"], view["height"], c["type"], c["clip_start"], c["clip_end"],
            c["matrices"].tobytes(), c["viewplane"].tobytes())


def _value(v):
    if isinstance(v, bpy.types.ID):
        return (type(v).__name__, v.name)
    if isinstance(v, str):
        return v
    try:
        return tuple(v)
    except TypeError:
        return v


def _props(group, skip=()):
    if group is None:
        return ()
    return tuple((p.identifier, _value(getattr(group, p.identifier)))
                 for p in group.bl_rna.properties if p.identifier != "rna_type" and p.identifier not in skip)


# The scene's settings only final renders read: the viewport has its own
# samples and noise threshold, Fast GI bounces and volume step rate, no tiles,
# no motion blur and no view layer samples. Changing them leaves the Rendered
# viewport as it is, as in Blender's Cycles (a Render sampling preset, say).
FINAL_ONLY = frozenset(("samples", "use_adaptive_sampling", "adaptive_threshold", "use_auto_tile", "tile_size",
                        "volume_step_rate", "ao_bounces_render", "motion_steps", "use_layer_samples"))


# The scene's settings the Rendered viewport changes in place (the integrator,
# the film and the viewport's own samples: sync.integrator_settings), as
# Blender's Cycles syncs its integrator at every update: Light Paths and their
# presets, Viewport Sampling and its presets, Fast GI, Render > Volumes and
# Film > Transparent change the session's scene in place, the fur and the
# BVHs kept.
IN_PLACE = frozenset(("preview_samples", "use_preview_adaptive_sampling", "preview_adaptive_threshold", "seed",
                      "clamp_indirect", "max_bounces", "diffuse_bounces", "glossy_bounces", "transmission_bounces",
                      "volume_bounces", "transparent_max_bounces", "min_light_bounces", "min_transparent_bounces",
                      "sample_clamp_direct", "blur_glossy", "caustics_reflective", "caustics_refractive",
                      "use_fast_gi", "fast_gi_method", "ao_bounces", "use_light_tree", "light_sampling_threshold",
                      "volume_biased", "volume_preview_step_rate", "volume_max_steps", "film_transparent_glass",
                      "film_transparent_roughness"))


def settings_signature(depsgraph):
    """What the viewport renders that changes without telling the depsgraph:
    the addon's own settings (scene, view layer, Fur objects), the frame and
    the view layer's settings, but for those changed in place (IN_PLACE, Film
    > Transparent: shading_signature). A change syncs the scene again."""
    scene, view_layer = depsgraph.scene, depsgraph.view_layer
    furs = tuple((ob.name, _props(ob.bicycles_fur)) for ob in scene.objects
                 if getattr(ob, "bicycles_fur", None) is not None and ob.bicycles_fur.enabled)
    r = scene.render
    # Performance > Viewport > Pixel Size (Automatic follows the interface's
    # pixel size): a new session, as in Blender's Cycles.
    pixel_size = (r.preview_pixel_size, bpy.context.preferences.system.pixel_size)
    return (scene.frame_current, pixel_size, _props(scene.bicycles, FINAL_ONLY | IN_PLACE),
            _props(getattr(view_layer, "bicycles", None)), furs,
            view_layer.samples, view_layer.use_sky, view_layer.use_solid,
            view_layer.material_override.name if view_layer.material_override else "",
            scene.world.name if scene.world else "", view_layer.world_override.name
            if getattr(view_layer, "world_override", None) else "")


def shading_signature(depsgraph):
    """What the viewport changes in place (update) that changes without
    telling the depsgraph: the addon's own settings of the world (Sampling
    Method, Map Resolution, Max Bounces and the rest) and of the scene's
    lights, and the scene's settings of the integrator, the film and the
    viewport's samples (IN_PLACE, Film > Transparent). A change updates the
    shading in place."""
    scene = depsgraph.scene
    world = scene.world
    s = scene.bicycles
    integrator = tuple((k, _value(getattr(s, k))) for k in sorted(IN_PLACE)) + \
        (("film_transparent", scene.render.film_transparent),)
    return (integrator, _props(getattr(world, "bicycles", None)) if world is not None else (),
            tuple((ob.name, _props(getattr(ob.data, "bicycles", None))) for ob in scene.objects
                  if ob.type == 'LIGHT'))


def _slot_materials(ob):
    """Names of the materials an object renders with: its material slots', or
    a Fur object's own material."""
    fur = getattr(ob, "bicycles_fur", None)
    if fur is not None and fur.enabled:
        return {fur.material.name} if fur.material is not None else set()
    return {slot.material.name for slot in getattr(ob, "material_slots", ()) if slot.material is not None}


def update_kind(depsgraph):
    """What these depsgraph updates change in what the viewport renders: None
    (nothing: selection, a Scene update alone, camera moves and camera
    settings, as the view is read at every redraw), "shading" (materials, the
    world, lights, lights added, removed or hidden: changed in place, the fur
    and the BVHs kept, as Blender's Cycles syncs only what changed),
    "transform" (objects moved: moved in
    place, furs following their skins), "object" (an object's own settings:
    Object Info colour, pass index, visibility and the rest, changed in place
    as a move, furs taking them from their skins), several of these joined by
    spaces, or "scene" (anything else: the scene is synced and built again).

    Editing a material also updates every object and mesh using it, with
    is_updated_shading alone; an object updated that way without one of the
    updated materials in its slots changed one of its own settings. A Fur
    object's too: the move compares its settings with the session's and
    builds the scene again when they changed. Blender updates the collections
    when an object is added, removed, hidden or shown, or its holdout changes,
    and every object with them: lights then change in place ("shading"), and
    the move finds the mesh objects and furs that came, went or changed
    ("object"). An object moved or changed may have changed something else in
    the same update: the move compares every object's settings, material
    slots and every fur's settings with the session's, and builds the scene
    again when what differs cannot change in place."""
    shading_kind = transform = settings = False
    materials = {u.id.original.name for u in depsgraph.updates if isinstance(u.id, bpy.types.Material)}
    # Hair curves whose data was updated for its shading only: Blender updates
    # a Curves object's geometry when one of its materials is edited, its
    # Curves data only for shading (their points edited update the data's
    # geometry too).
    curves_shaded = {u.id.original.name for u in depsgraph.updates
                     if isinstance(u.id, bpy.types.Curves) and not u.is_updated_geometry}
    curves_edited = {u.id.original.name for u in depsgraph.updates
                     if isinstance(u.id, bpy.types.Curves) and u.is_updated_geometry}
    for u in depsgraph.updates:
        idb = u.id
        if isinstance(idb, bpy.types.Object):
            if idb.type == 'CAMERA':
                continue
            if idb.type == 'LIGHT':
                shading_kind = True
                continue
            if u.is_updated_geometry and idb.type == 'CURVES' and not u.is_updated_transform and \
                    idb.data is not None and idb.data.original.name in curves_shaded and \
                    idb.data.original.name not in curves_edited and _slot_materials(idb) & materials:
                # A Curves object using an edited material: changed in place.
                shading_kind = True
                continue
            if u.is_updated_geometry:
                return "scene"
            if idb.type not in sync.RENDER_TYPES and idb.type != 'EMPTY' and not u.is_updated_transform:
                # A type the addon does not render (point clouds, armatures):
                # its own settings change nothing the viewport shows. Blender
                # updates it with every other object when one is hidden or
                # shown.
                continue
            if u.is_updated_transform:
                transform = True
            elif _slot_materials(idb) & materials:
                shading_kind = True
            elif idb.type in sync.RENDER_TYPES or idb.type == 'EMPTY':
                # One of its own settings (Object Info colour, pass index,
                # visibility and the rest; an instancer's, which its
                # instances take): changed in place, as a move. A Fur
                # object's own settings are compared by the move, which
                # builds the scene again when they changed.
                settings = True
            else:
                return "scene"
        elif isinstance(idb, bpy.types.Collection):
            # An object added, removed, hidden or shown, or a holdout
            # changed: the lights are matched by name, the mesh objects and
            # furs compared by the move.
            shading_kind = settings = True
        elif isinstance(idb, (bpy.types.Material, bpy.types.World, bpy.types.Light)):
            shading_kind = True
        elif isinstance(idb, bpy.types.NodeTree) and idb.bl_idname == "ShaderNodeTree":
            shading_kind = True
        elif isinstance(idb, (bpy.types.Mesh, bpy.types.Curves)) and not u.is_updated_geometry and \
                {m.name for m in idb.original.materials if m is not None} & materials:
            # The mesh or hair curves of an object using an edited material.
            shading_kind = True
        elif isinstance(idb, _SCENE_TYPES):
            return "scene"
    kinds = [k for k, on in (("shading", shading_kind), ("transform", transform), ("object", settings)) if on]
    return " ".join(kinds) or None


def needs_sync(depsgraph):
    """Whether these depsgraph updates change what the viewport renders (see
    update_kind)."""
    return update_kind(depsgraph) is not None


def forget_edited_rests(depsgraph, frame):
    """Drops the rest poses of skins edited at `frame` (the frame the viewport
    last synced): their mesh at the bind frame may have changed too, so it is
    read again. Updates that come with a frame change are animation, not
    edits."""
    if depsgraph.scene.frame_current != frame or not sync.VIEWPORT_RESTS:
        return []
    edited = {u.id.original.name for u in depsgraph.updates
              if isinstance(u.id, bpy.types.Object) and u.is_updated_geometry}
    dropped = [k for k in sync.VIEWPORT_RESTS if k[0] in edited]
    for k in dropped:
        del sync.VIEWPORT_RESTS[k]
    return dropped


def _tag_redraw():
    wm = bpy.context.window_manager
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for space in area.spaces:
                if space.type == 'VIEW_3D' and space.shading.type == 'RENDERED':
                    area.tag_redraw()
                    break


def _tick(state):
    """Redraws Rendered viewports while a session renders or builds."""
    if not state.alive:
        state.ticking = False
        return None
    try:
        _tag_redraw()
    except (AttributeError, ReferenceError, RuntimeError):
        pass
    if state.idle():
        state.ticking = False
        return None
    return 0.1


def _read_rests(state, scene_name, keys):
    """Reads the skins' rest poses: the scene at each bind frame, then back.
    Runs from a timer, between redraws, where changing frames is allowed."""
    if not state.alive:
        return None
    scene = bpy.data.scenes.get(scene_name)
    if scene is None:
        state.rest_error = "the scene %s is gone" % scene_name
        state.reading_rests = False
        return None
    screen = bpy.context.screen
    if screen is not None and screen.is_animation_playing:
        return 0.5  # Not while playing: try again once it stops.
    frame, subframe = scene.frame_current, scene.frame_subframe
    read = {}
    try:
        for bind in sorted({b for _, b in keys}):
            scene.frame_set(bind)
            dg = bpy.context.evaluated_depsgraph_get()
            for name, b in keys:
                if b != bind:
                    continue
                ob = bpy.data.objects.get(name)
                p = sync.evaluated_positions(ob.evaluated_get(dg)) if ob is not None else None
                read[(name, b)] = p if p is not None else False
    except (RuntimeError, ReferenceError) as e:
        state.rest_error = "the skins' rest poses could not be read: %s" % e
        state.reading_rests = False
        return None
    finally:
        scene.frame_set(frame, subframe=subframe)
    sync.VIEWPORT_RESTS.update(read)
    state.rests_read.update(read)
    state.reading_rests = False
    state.need_sync = True
    _tag_redraw()
    return None


class ViewportState:
    """A Rendered viewport's session, built in a thread of its own. Nothing here
    refers to the render engine."""

    def __init__(self, module):
        self.module = module
        self.lock = threading.Lock()
        self.alive = True
        self.generation = 0
        self.session = None
        # Image files (packed and generated images) the session reads, kept
        # until it stops.
        self.files = None
        self.building = False
        self.threads = []
        self.error = ""
        self.status = ""
        self.fur_made = 0
        self.done = False
        self.seq = 0
        # (width, height, float32 RGBA pixels, drawn width, drawn height): the
        # drawn size is larger while the session renders at a lower
        # resolution.
        self.frame = None
        self.frame_new = False
        # The frames taken since the session started or the view last moved
        # (the first 32): (width, height, drawn width, drawn height, seconds
        # after).
        self.frames_since_reset = []
        self.view = None  # the view the session renders
        self.reset_time = 0.0
        self.seq_at_reset = 0
        self.need_sync = True
        # Materials, the world or lights changed: updated in place once the
        # session is there.
        self.need_shading = False
        # Objects moved: moved in place once the session is there.
        self.need_transform = False
        # Each mesh object's placement (sync.placement, frozen) by name, as
        # the session was built: a move that changed anything else builds
        # the scene again.
        self.placements = {}
        # Moves applied in place since the state was made.
        self.moves = 0
        # The Object and Instancer attributes the scene was built with: a
        # material reading another needs the scene built again.
        self.requested = None
        # Scenes built and in-place updates applied since the state was made,
        # and why the last update could not be applied in place.
        self.builds = 0
        self.updates = 0
        self.rebuild_reason = ""
        # Image files the in-place updates' shaders read, kept until the
        # session stops.
        self.update_files = []
        self.signature = None
        # shading_signature as last updated: a change updates in place.
        self.shading_signature = None
        # The frame the scene was last synced at.
        self.synced_frame = None
        self.reading_rests = False
        # The frame changes reading the rest poses are not edits.
        self.ignore_updates = False
        self.rests_read = {}
        self.rest_error = ""
        self.ticking = False
        # Lines the session logged (warnings, errors) not shown yet, and all
        # of them since the last build.
        self.log_new = []
        self.log = []
        _STATES.add(self)

    def idle(self):
        return not (self.building or self.reading_rests or self.need_sync or self.need_shading or
                    self.need_transform or (self.session is not None and not self.done))

    def wake(self):
        if not self.ticking and self.alive:
            self.ticking = True
            bpy.app.timers.register(functools.partial(_tick, self), first_interval=0.1)

    def start(self, desc, view, files):
        """Stops the session running (in the builder thread) and builds the
        new one from `desc`, which reads `files`."""
        with self.lock:
            self.generation += 1
            gen, old, old_files = self.generation, self.session, [self.files] + self.update_files
            self.session, self.files, self.update_files = None, None, []
            self.builds += 1
            self.building = True
            self.error = ""
            self.done = False
        t = threading.Thread(target=self._build, args=(desc, view, files, gen, old, old_files),
                             name="Bicycles viewport")
        self.threads = [x for x in self.threads if x.is_alive()] + [t]
        t.start()
        self.wake()

    def _build(self, desc, view, files, gen, old, old_files):
        module = self.module
        if old is not None:
            module.viewport_stop(old)
            old = None
        for f in old_files:
            if f is not None:
                f.cleanup()
        with self.lock:
            current = gen == self.generation and self.alive
        session, error = None, ""
        if current:
            try:
                session = module.viewport_start(desc)
            except (ValueError, RuntimeError, TypeError, MemoryError) as e:
                error = str(e) or type(e).__name__
        with self.lock:
            if gen == self.generation and self.alive:
                self.session, session = session, None
                self.files, files = files, None
                self.building = False
                self.error = error
                self.status = "" if error else "Starting"
                self.view = view_key(view)
                self.seq = 0
                self.seq_at_reset = 0
                self.frames_since_reset = []
                self.log = []
                self.reset_time = time.monotonic()
        if session is not None:
            # Superseded by a newer build, or the viewport closed meanwhile.
            module.viewport_stop(session)
        if files is not None:
            files.cleanup()

    def stop(self, wait=True):
        """Stops the session and any build; with `wait`, until they are gone."""
        with self.lock:
            self.alive = False
            self.generation += 1
            session, self.session = self.session, None
            files, self.files = [self.files] + self.update_files, None
            self.update_files = []
        if session is not None:
            self.module.viewport_stop(session)
        for f in files:
            if f is not None:
                f.cleanup()
        if wait:
            for t in self.threads:
                if t is not threading.current_thread():
                    t.join()
        self.threads = []
        _STATES.discard(self)

    def update(self, desc, files):
        """Changes the session's materials, world and lights in place from
        `desc` (sync.shading_description), which reads `files`. Returns
        "applied", "busy" (the session is updating its scene or is not built
        yet: try again later) or "rebuild" (the scene needs building again:
        the description has an error, which the new build then shows).
        Lights added, removed, renamed or of another type, and the world's
        Sampling Method to or from None, change in place."""
        with self.lock:
            session = self.session
        if session is None:
            files.cleanup()
            return "busy" if self.building else "rebuild"
        try:
            r = self.module.viewport_update(session, desc)
        except (ValueError, RuntimeError) as e:
            r = "rebuild: " + str(e)
        if r != "applied":
            files.cleanup()
            if r.startswith("rebuild"):
                self.rebuild_reason = r[len("rebuild: "):]
                return "rebuild"
            return "busy"
        with self.lock:
            if self.session is session:
                self.update_files.append(files)
                files = None
            self.updates += 1
            # Sampling starts again, as after a view move.
            self.reset_time = time.monotonic()
            self.seq_at_reset = self.seq
            self.frames_since_reset = []
            self.done = False
        if files is not None:
            # The session was replaced meanwhile.
            files.cleanup()
        return "applied"

    def move(self, objects, placements):
        """Moves the session's objects in place and changes their settings
        (pass index, Object Info, visibility and the rest) from `objects` and
        `placements` (sync.transform_description), furs following their
        skins. Returns "applied", "unchanged" (nothing changed), "busy" (try
        again later) or "rebuild" (an object's materials changed, an object
        left out of the session changed or is new, a fur's own settings
        changed with its skin's, an object of the session is gone, a fur is
        now placed on other objects, or the description has an error, which
        the new build then shows)."""
        with self.lock:
            session = self.session
        if session is None:
            return "busy" if self.building else "rebuild"
        left_out = self.placements.get(sync.LEFT_OUT, frozenset())
        for name, p in self.placements.items():
            if name == sync.LEFT_OUT:
                continue
            q = placements.get(name)
            if isinstance(name, tuple):
                # A fur: its own settings are compared with its skin's.
                if q != p:
                    self.rebuild_reason = "fur %s %s" % (
                        name[1], "is gone" if q is None else
                        "changed (its own settings, or which of them its skin's now equal)")
                    return "rebuild"
                continue
            if q is None or q == p:
                # One of the session's objects gone: the module says so.
                continue
            if name in left_out:
                self.rebuild_reason = "object %s, left out of the scene, changed" % name
                return "rebuild"
            if dict(q).get("slots") != dict(p).get("slots"):
                self.rebuild_reason = "object %s renders with other materials" % name
                return "rebuild"
        for name in placements:
            if name != sync.LEFT_OUT and name not in self.placements:
                self.rebuild_reason = "%s %s is new" % (("fur", name[1]) if isinstance(name, tuple) else
                                                        ("object", name))
                return "rebuild"
        try:
            r = self.module.viewport_transforms(session, objects)
        except (ValueError, RuntimeError) as e:
            r = "rebuild: " + str(e)
        if r.startswith("rebuild"):
            self.rebuild_reason = r[len("rebuild: "):]
            return "rebuild"
        if r != "applied":
            return r
        # Compared with these from now on; the objects left out stay the
        # session's (an object hidden since stays there unseen).
        self.placements = dict(placements)
        self.placements[sync.LEFT_OUT] = left_out
        with self.lock:
            self.moves += 1
            # Sampling starts again, as after a view move.
            self.reset_time = time.monotonic()
            self.seq_at_reset = self.seq
            self.frames_since_reset = []
            self.done = False
        return "applied"

    def show(self, view):
        """Hands the view to the session when it moved, at most once per new
        frame or 0.25 s while it keeps moving, and takes the latest pixels."""
        with self.lock:
            session = self.session
        if session is None:
            return
        module = self.module
        key = view_key(view)
        now = time.monotonic()
        if key != self.view and (self.seq != self.seq_at_reset or now - self.reset_time > 0.25):
            try:
                moved = module.viewport_view(session, view["camera"], view["width"], view["height"])
            except (ValueError, RuntimeError) as e:
                self.error = str(e)
                moved = False
            if moved:
                self.view = key
                self.reset_time = now
                self.seq_at_reset = self.seq
                self.frames_since_reset = []
                self.done = False
        r = module.viewport_poll(session, self.seq)
        if r is None:
            return
        self.status = r.get("status", "")
        # How many times the session's furs were made (all together).
        self.fur_made = r.get("fur_made", 0)
        lines = r.get("log") or []
        self.log_new.extend(lines)
        self.log.extend(lines)
        if r.get("error"):
            self.error = r["error"]
        self.done = bool(r.get("done")) and self.view == key
        if "pixels" in r:
            x, y, w, h = r["rect"]
            # The size the pixels cover: larger than w x h while the session
            # renders at a lower resolution (its first passes after a view
            # move, or a pixel size above 1).
            full_w, full_h = r.get("size", (w, h))
            self.seq = r["seq"]
            if x == 0 and y == 0 and w > 0 and h > 0:
                self.frame = (w, h, r["pixels"], max(full_w, w), max(full_h, h))
                self.frame_new = True
                if len(self.frames_since_reset) < 32:
                    self.frames_since_reset.append((w, h, max(full_w, w), max(full_h, h),
                                                    time.monotonic() - self.reset_time))


def stop_all():
    for state in list(_STATES):
        state.stop()


atexit.register(stop_all)


class ViewportDraw:
    """The latest frame as a texture, drawn in display space."""

    def __init__(self):
        self.texture = None
        self.size = None

    def update(self, w, h, pixels, full_w=None, full_h=None):
        """A frame of w x h pixels, drawn over full_w x full_h (larger when it
        was rendered at a lower resolution)."""
        import gpu
        data = gpu.types.Buffer('FLOAT', w * h * 4, np.frombuffer(pixels, dtype=np.float32))
        self.texture = gpu.types.GPUTexture((w, h), format='RGBA16F', data=data)
        self.size = (full_w or w, full_h or h)

    def draw(self):
        if self.texture is None:
            return
        from gpu_extras.presets import draw_texture_2d
        draw_texture_2d(self.texture, (0, 0), self.size[0], self.size[1])
