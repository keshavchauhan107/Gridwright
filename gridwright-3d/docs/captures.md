# Captures: real places under the network

A capture shows a place as it was photographed, from every side: trees, façades, access roads, everything the network's data
does not have. It is made from ordinary photos, as millions of small coloured clouds (Gaussian splats). The model of the
network is drawn over it and stays what counts: a capture has no elements and no voltages, and thin wires are often
missing in it.

- [See an example](#see-an-example)
- [Before you take photos](#before-you-take-photos)
- [Take the photos](#take-the-photos)
- [Make the capture](#make-the-capture)
- [Add a file that exists already](#add-a-file-that-exists-already)
- [Put it in its place](#put-it-in-its-place)
- [What happens to the file](#what-happens-to-the-file)
- [Limits](#limits)

## See an example

```bash
cd gridwright-3d
uv run gridwright-3d capture demo             # fetches 73 MB: houses in Plymouth, Minnesota
cd ../backend
uv run gridwright demo-network                # writes demo-network.nahb, a small made-up network for that place
```

Import `demo-network.nahb` in the app, open the feeder and press **3D**. Two transformers and the street lamp of the
made-up network stand where the photos show real ones. The overhead line across the lawn is a plan.

The photos were taken by Matthew Guertin (2026, CC BY 4.0); the full credit is in
[`demo-capture.yaml`](../assets/demo-capture.yaml) and is shown in the app beside the capture.

## Before you take photos

- **The owner agrees.** Ask in writing before you photograph a substation or private ground, and say who will see the
  capture.
- **The flight is allowed.** Drones need the permission that your country asks for, and distance from live parts. The
  grid operator's safety rules come first.
- **People stay unknown.** Blur faces, number plates and the inside of homes in the photos *before* you make a capture.
  Afterwards it is too late, because every splat is a mixture of many photos. Gridwright does not do this for you and does not
  check it.
- **Substations are sensitive.** A capture shows locks, fences and cameras. Keep the photos and the capture where only
  those can open them who may.

## Take the photos

| | Advice |
|---|---|
| How many | 60 to 300. Every spot should be in at least five photos from different places |
| Overlap | About 80 % from one photo to the next |
| Paths | Circles around the place at two or three heights, camera tilted 30 to 60° down. Do not only fly straight on: from photos on one line, the place on the map cannot be found |
| Poles and wires | One extra circle, close to them |
| Light | A cloudy day. Shadows that wander look like stains |
| Camera | Fixed exposure and zoom, sharp photos, nothing that moves |
| Position | Leave the GPS of the camera on. It puts the capture on the map to within some metres; with RTK, to centimetres |

A place of about 200 m across is a good size. A phone on a long stick does for a transformer or a cabinet.

## Make the capture

Two free programs do the hard work. Neither needs an NVIDIA graphics card.

| Program | For | Licence | Tried with |
|---|---|---|---|
| [COLMAP](https://colmap.github.io/) 4 | Finds out where each photo was taken from | BSD | 4.2.1 |
| [Brush](https://github.com/ArthurBrussee/brush) | Trains the splats on graphics cards of any make | Apache-2.0 | 0.3.0 |

Install both and either put them on the `PATH` or say where they are:

```bash
export GRIDWRIGHT_3D_COLMAP=/path/to/colmap
export GRIDWRIGHT_3D_BRUSH=/path/to/brush_app
uv run gridwright-3d capture make photos/ --name "Corner of Mill Street" --credit "Your name, 2026"
```

The command then works alone: it finds marks in the photos, compares them, finds the cameras, lays everything on the map by
the GPS of the photos, trains, and adds the capture. **It can be stopped at any time.** Started again with the same photos and
options, it goes on with the first step that is not finished; a training that was stopped begins anew.

| Option | Default | Meaning |
|---|---|---|
| `--size` | 1600 | Pixels on the longer side of the photos in the training. More shows more and takes longer |
| `--steps` | 30000 | Steps of the training. 7000 are enough for a first look |
| `--splats` | 3000000 | No more splats than this |
| `--work` | beside the photos | Folder for all that is made on the way. Delete it when you are content |

**How long it takes.** Measured with 59 drone photos of a few houses on a laptop without a graphics card of its own (Intel
i5-10310U, 16 GB), with `--size 1000 --steps 7000`: 71 minutes in all. Finding marks took 5, comparing 11, finding the cameras
2 and the training 53. Houses, windows and fences are easy to recognise. The default of 30000 steps was not tried on this
laptop: expect several hours without a strong graphics card.

**How well it lies.** The GPS of a drone is only good to some metres: in this test the whole place lay 4.4 m beside its true
position. So give it points before you measure anything in it, see [Put it in its place](#put-it-in-its-place).

If "less than half of the photos fit together", they overlap too little or are blurred.

## Add a file that exists already

Files with splats from other programs can be added as **PLY**, **SPZ** or **SOG**: in the app under **Captures → Add a
capture**, or with the command:

```bash
uv run gridwright-3d capture add place.spz --name "Mill Street" --credit "Who made it" --licence "CC BY 4.0"
```

If you know that the axes of the file point east, north and up, in metres, give the place of its origin with
`--lon --lat --georeferenced`. Otherwise it is put on the map with points. `--help` lists what else can be said about it.

Check the licence of the file and of the program that made it. The first program for Gaussian splats, by Inria, may only be
used for research.

## Put it in its place

In the 3D view, open **Captures** and press **Place…**

1. Click something **in the photographs** that the network has too: the foot of a pole, the middle of a transformer.
2. Click **the same thing in the model**, or type its latitude and longitude.
3. Do this for at least five things that are far apart, and press **Save this place**.

From four points on, the panel says how far off each point is, **judged by the place that the other points give**. That is
stricter than how well a point fits a place it helped to find: a point that was matched wrongly pulls the capture towards
itself and looks better than it is. A point that is more than 0.3 m off is marked. Look at it from another side, remove
it if it is wrong, and click it again.

Four points can hide a wrong one; five rarely do. In our own test the white post beside a street lamp was taken for the
lamp. With four points this looked like 0.18 m at most. The fifth point gave it away.

One point moves a capture without turning it, which is enough if its photos already told the direction and size.

**How exact it gets.** The example was added a second time without its position, turned by 25° and 20 % too large, and
placed in the app with five things whose real places were measured in photos that the capture was not made from. After the wrong
post had been corrected, every point was within 0.11 m of where the other four put it.

A saved place also changes the ground: inside the capture, poles stand on the photographed ground instead of on the
elevation model, and within 30 m around it one goes over into the other.

## What happens to the file

Import takes one to three minutes for four million splats. The steps:

1. **Up is found** from flat ground, roofs and walls, unless the file says it.
2. **The edge is found**: only what the photos show well is kept. Dirt in the sky goes; splats up to 30 m *below* the ground
   stay, as they give thin grass its colour.
3. **What nobody can see is dropped**: the splats that together give a thousandth of the light, about a tenth of all.
4. **Colours are fixed**: a splat can have another colour from each side. The mean from above and around is kept, which makes
   the files several times smaller; reflections no longer move.
5. **Tiles are cut**, from coarse to fine, so that a small computer loads and draws only what it needs. The format is 3D
   Tiles with `KHR_gaussian_splatting` ([tiles.md](tiles.md#captures)), an open standard.

Captures lie in `GRIDWRIGHT_3D_CAPTURES_DIR` (by default `~/.gridwright-3d/captures`), each with the file it was made from. This is
not a cache: **what is deleted there has to be added again**. `gridwright-3d capture list` and `capture delete` show and
remove them.

## Limits

- From nearer than the photos were taken, everything is soft.
- Wires, insulators and other thin things are incomplete. Never measure clearances in a capture; the
  [clearance check](../README.md#clearance-check) uses the model.
- Reflections, water and glass look wrong from some sides.
- A capture shows one day. The credit is a good place for its date.
- The clearance check uses the ground of a placed capture, but not its trees and houses.
