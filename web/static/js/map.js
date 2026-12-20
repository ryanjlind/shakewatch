const ARCGIS_IMAGERY_URL = 'https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer';

const ALERT_COLORS = {
    green: '#2ecc71',
    yellow: '#f1c40f',
    orange: '#e67e22',
    red: '#e74c3c',
};

let viewer;
let points;
let uncertainty;

export async function initMap(onPick) {
    const imagery = await Cesium.ArcGisMapServerImageryProvider.fromUrl(ARCGIS_IMAGERY_URL);
    viewer = new Cesium.Viewer('cesiumContainer', {
        animation: false,
        timeline: false,
        sceneModePicker: false,
        baseLayerPicker: false,
        geocoder: false,
        homeButton: false,
        navigationHelpButton: false,
        fullscreenButton: false,
        infoBox: false,
        selectionIndicator: false,
        baseLayer: new Cesium.ImageryLayer(imagery),
    });
    viewer.scene.globe.enableLighting = false;
    // Darken the imagery so the points carry the colour.
    viewer.imageryLayers.get(0).brightness = 0.55;
    viewer.camera.setView({ destination: Cesium.Cartesian3.fromDegrees(-150, 25, 22_000_000) });

    points = viewer.scene.primitives.add(new Cesium.PointPrimitiveCollection());

    new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas).setInputAction(click => {
        const picked = viewer.scene.pick(click.position);
        if (picked && picked.primitive instanceof Cesium.PointPrimitive && picked.id) {
            onPick(picked.id);
        }
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK);
}

function depthColor(depth, type) {
    if (type !== 'earthquake') return Cesium.Color.fromCssColorString('#9aa5b1');
    if (depth == null || depth < 35) return Cesium.Color.fromCssColorString('#ffd23f');
    if (depth < 70) return Cesium.Color.fromCssColorString('#ff7f11');
    if (depth < 300) return Cesium.Color.fromCssColorString('#e03b5a');
    return Cesium.Color.fromCssColorString('#7b2cbf');
}

function pixelSize(mag) {
    return Math.min(28, 3 + Math.max(mag ?? 0, 0) ** 1.7);
}

export function showEvents(data) {
    points.removeAll();
    for (let i = 0; i < data.id.length; i++) {
        const alert = data.alert[i];
        points.add({
            id: data.id[i],
            position: Cesium.Cartesian3.fromDegrees(data.lon[i], data.lat[i]),
            pixelSize: pixelSize(data.mag[i]),
            color: depthColor(data.depth[i], data.type[i]).withAlpha(0.85),
            outlineColor: alert ? Cesium.Color.fromCssColorString(ALERT_COLORS[alert] ?? '#ffffff') : Cesium.Color.BLACK.withAlpha(0.4),
            outlineWidth: alert ? 3 : 1,
        });
    }
}

export function showUncertainty(data) {
    clearUncertainty();
    const instances = [];
    for (let i = 0; i < data.lon.length; i++) {
        instances.push(new Cesium.GeometryInstance({
            geometry: new Cesium.CircleOutlineGeometry({
                center: Cesium.Cartesian3.fromDegrees(data.lon[i], data.lat[i]),
                radius: data.h_err_km[i] * 1000,
            }),
            attributes: {
                color: Cesium.ColorGeometryInstanceAttribute.fromColor(Cesium.Color.CYAN.withAlpha(0.6)),
            },
        }));
    }
    if (instances.length === 0) return;
    uncertainty = viewer.scene.primitives.add(new Cesium.Primitive({
        geometryInstances: instances,
        appearance: new Cesium.PerInstanceColorAppearance({ flat: true, translucent: true }),
        asynchronous: true,
    }));
    // Keep the points drawn above the circles.
    viewer.scene.primitives.raiseToTop(points);
}

export function clearUncertainty() {
    if (uncertainty) {
        viewer.scene.primitives.remove(uncertainty);
        uncertainty = null;
    }
}

export function flyTo(lon, lat) {
    viewer.camera.flyTo({ destination: Cesium.Cartesian3.fromDegrees(lon, lat, 3_000_000) });
}
