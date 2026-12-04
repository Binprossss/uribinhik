# Colorimetría Hikvision para UrbanBuild v8

Paleta tomada de hikvision.com: rojo #D7150E, azul #3157A1 / #007BFF, cian #00A7E2, fondo blanco, Open Sans, botones en píldora y radio de 8px.

- `css/hikvision.css` (nuevo): tokens y ajustes. Se carga al final del `<head>` de todas las páginas, excepto videourban.html.
- Rojo anterior #c9122f → #D7150E en css/*.css, js/*.js y HTML (config de Tailwind incluida: hikred, hover #B01009, light #FDECEA).
- No se tocó lógica, API, RAG ni CUDA. El modo oscuro existente (js/dark.js) sigue funcionando.

## Extras (js/hik-extras.js + final de css/hikvision.css)
- Barra superior oscura con accesos rápidos (todas las páginas excepto videourban.html).
- Mega-menú con fotos al pasar el cursor sobre los 4 módulos, y menú "Recursos".
- Inicio: sección "Casos de uso" con fotos y banner "Pregúntale a URBIN" antes de las preguntas frecuentes.
- Pie de página con 4 columnas (UrbanBuild, Módulos, Recursos, Institución).
Fotos (Unsplash, elegidas por tema): cruce peatonal, ciclovía, vista aérea de ciudad, obra vial, intersección, calle con edificios. Para cambiarlas edita los URL al inicio de js/hik-extras.js. Se acredita Unsplash en el pie.

## Mapa del modal URBIN (rediseño según captura)
- Barra de herramientas sobre el mapa: A-B, Polígono, Radio 100/300/500 m (con ✕) y Limpiar. (index.html + css/hikvision.css)
- Popup del pin: coordenadas, botón rojo "Consultar ubicación", botón gris "Quitar ubicación" y enlaces a COS/CUS y Google Maps. (js/app3.js)
- Barra oscura inferior con la dirección y botón "Consultar". (js/hik-map.js)
- El radio ahora admite 500 m (js/app2.js).
