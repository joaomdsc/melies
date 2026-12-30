/**
 * Interactive Paris cinema map controller.
 * Renders GeoJSON MapPayload via Google Maps JS API when a browser key is provided,
 * falling back seamlessly to Leaflet + OpenStreetMap tiles otherwise.
 */

const PARIS_CENTER = { lat: 48.8566, lng: 2.3522 };

const CATEGORY_COLORS = {
  cinematheque: "#d9a441",
  art_et_essai: "#c84b31",
  independent: "#7b68ee",
  multiplex: "#3b82f6",
};

function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function buildPopupHtml(props) {
  if (props.kind === "origin") {
    return `<strong>Origin:</strong> ${escapeHtml(props.name)}`;
  }
  const passes = (props.accepted_passes || []).join(", ") || "Standard tickets";
  const metros = (props.nearest_metros || []).slice(0, 2).join(" · ");
  const dirLink = props.directions_url
    ? `<br/><a href="${escapeHtml(props.directions_url)}" target="_blank" rel="noopener">Directions in Google Maps ↗</a>`
    : "";
  return `
    <div style="font-size:13px;line-height:1.4;color:#111;">
      <strong>${escapeHtml(props.name)}</strong> (${escapeHtml(props.arrondissement)}e)<br/>
      <span>${escapeHtml(props.public_address)}</span><br/>
      <small>Metro: ${escapeHtml(metros)}</small><br/>
      <small>Passes: ${escapeHtml(passes)} · Standard: €${escapeHtml(props.standard_price_eur)}</small>
      ${dirLink}
    </div>
  `;
}

function loadGoogleMapsScript(apiKey) {
  return new Promise((resolve, reject) => {
    if (window.google && window.google.maps) {
      resolve(window.google.maps);
      return;
    }
    const script = document.createElement("script");
    script.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(apiKey)}`;
    script.async = true;
    script.onload = () => resolve(window.google.maps);
    script.onerror = () => reject(new Error("Google Maps JS failed to load"));
    document.head.appendChild(script);
  });
}

export class ParisMapController {
  constructor(containerId, badgeId) {
    this.containerEl = document.getElementById(containerId);
    this.badgeEl = document.getElementById(badgeId);
    this.provider = "leaflet";
    this.leafletMap = null;
    this.leafletLayer = null;
    this.googleMap = null;
    this.googleOverlays = [];
  }

  async init(config) {
    if (config.maps_provider === "google" && config.google_maps_js_api_key) {
      try {
        await loadGoogleMapsScript(config.google_maps_js_api_key);
        this.provider = "google";
        this.googleMap = new window.google.maps.Map(this.containerEl, {
          center: PARIS_CENTER,
          zoom: 13,
          mapTypeControl: false,
        });
        this.badgeEl.textContent = "Google Maps";
        return;
      } catch {
        // Gracefully degrade to Leaflet if Google Maps script cannot load
      }
    }

    this.provider = "leaflet";
    if (window.L) {
      this.leafletMap = window.L.map(this.containerEl).setView(
        [PARIS_CENTER.lat, PARIS_CENTER.lng],
        13
      );
      window.L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(this.leafletMap);
      this.leafletLayer = window.L.layerGroup().addTo(this.leafletMap);
      this.badgeEl.textContent = "OpenStreetMap (Leaflet)";
    } else {
      this.badgeEl.textContent = "Map unavailable offline";
    }
  }

  renderPayload(payload) {
    if (!payload || !Array.isArray(payload.features)) return;
    if (this.provider === "google" && this.googleMap) {
      this._renderGoogle(payload);
    } else if (this.leafletMap && this.leafletLayer) {
      this._renderLeaflet(payload);
    }
  }

  _renderLeaflet(payload) {
    this.leafletLayer.clearLayers();
    const bounds = [];

    for (const feature of payload.features) {
      const geom = feature.geometry || {};
      const props = feature.properties || {};
      if (geom.type === "Point" && Array.isArray(geom.coordinates)) {
        const [lon, lat] = geom.coordinates;
        bounds.push([lat, lon]);
        const color =
          props.kind === "origin"
            ? "#3fb984"
            : CATEGORY_COLORS[props.category] || "#c84b31";
        const marker = window.L.circleMarker([lat, lon], {
          radius: props.kind === "origin" ? 8 : 9,
          fillColor: color,
          color: "#ffffff",
          weight: 2,
          opacity: 1,
          fillOpacity: 0.92,
        }).bindPopup(buildPopupHtml(props));
        marker.addTo(this.leafletLayer);
      } else if (geom.type === "LineString" && Array.isArray(geom.coordinates)) {
        const latLngs = geom.coordinates.map(([lon, lat]) => [lat, lon]);
        latLngs.forEach((pt) => bounds.push(pt));
        window.L.polyline(latLngs, {
          color: "#d9a441",
          weight: 4,
          opacity: 0.85,
        }).addTo(this.leafletLayer);
      }
    }

    if (bounds.length > 1) {
      this.leafletMap.fitBounds(bounds, { padding: [36, 36], maxZoom: 15 });
    } else if (payload.center) {
      this.leafletMap.setView(
        [payload.center.latitude, payload.center.longitude],
        payload.zoom || 14
      );
    }
  }

  _renderGoogle(payload) {
    for (const overlay of this.googleOverlays) {
      overlay.setMap(null);
    }
    this.googleOverlays = [];

    const bounds = new window.google.maps.LatLngBounds();
    const infoWindow = new window.google.maps.InfoWindow();

    for (const feature of payload.features) {
      const geom = feature.geometry || {};
      const props = feature.properties || {};
      if (geom.type === "Point" && Array.isArray(geom.coordinates)) {
        const pos = { lat: geom.coordinates[1], lng: geom.coordinates[0] };
        bounds.extend(pos);
        const color =
          props.kind === "origin"
            ? "#3fb984"
            : CATEGORY_COLORS[props.category] || "#c84b31";
        const marker = new window.google.maps.Marker({
          position: pos,
          map: this.googleMap,
          title: props.name || "Paris Cinema",
          icon: {
            path: window.google.maps.SymbolPath.CIRCLE,
            scale: 9,
            fillColor: color,
            fillOpacity: 0.92,
            strokeColor: "#ffffff",
            strokeWeight: 2,
          },
        });
        marker.addListener("click", () => {
          infoWindow.setContent(buildPopupHtml(props));
          infoWindow.open(this.googleMap, marker);
        });
        this.googleOverlays.push(marker);
      } else if (geom.type === "LineString" && Array.isArray(geom.coordinates)) {
        const path = geom.coordinates.map(([lon, lat]) => {
          const p = { lat, lng: lon };
          bounds.extend(p);
          return p;
        });
        const poly = new window.google.maps.Polyline({
          path,
          strokeColor: "#d9a441",
          strokeWeight: 4,
          strokeOpacity: 0.9,
          map: this.googleMap,
        });
        this.googleOverlays.push(poly);
      }
    }

    if (!bounds.isEmpty() && payload.features.length > 1) {
      this.googleMap.fitBounds(bounds);
    } else if (payload.center) {
      this.googleMap.setCenter({
        lat: payload.center.latitude,
        lng: payload.center.longitude,
      });
      this.googleMap.setZoom(payload.zoom || 14);
    }
  }
}
