# Spotify Album Shuffler — Especificación

Webapp local para reordenar playlists de Spotify **por álbum**: cambia el orden de los álbumes sin romper el orden interno de cada uno. Corre en mi computador y la abro en el navegador.

## 1. Contexto y restricciones de la API (2026)

- **Development Mode** de Spotify: requiere que el dueño de la app tenga **Premium**. La app es solo para mi uso personal.
- **Redirect URI**: Spotify ya no acepta `localhost`; usar loopback explícito: `http://127.0.0.1:8888/callback`.
- **Auth**: Authorization Code con **PKCE** (sin client secret en el código). Guardar el token en un archivo de caché local y refrescarlo automáticamente.
- **Scopes**: `playlist-read-private playlist-read-collaborative playlist-modify-private playlist-modify-public`.
- **Endpoints de playlist renombrados (feb 2026)**: usar `/playlists/{id}/items` (GET, POST, PUT, DELETE), **no** `/tracks`. En los objetos de playlist el campo `tracks` pasó a llamarse `items`, y el `track` anidado pasó a llamarse `item`.
- Solo las playlists **propias** devuelven `items`. En la lista de playlists, mostrar las ajenas deshabilitadas, con una nota.
- Los **lookups en lote** (`GET /albums?ids=`, etc.) fueron eliminados. Por suerte el objeto track ya trae lo necesario (`album.id`, `album.name`, `album.release_date`, `album.release_date_precision`, `album.total_tracks`, `album.album_type`, `album.artists`, `disc_number`, `track_number`), así que no se debería necesitar ningún lookup extra.
- Manejar **429** respetando el header `Retry-After`, y paginar todo (límite de 100 por página en items).
- **No uses spotipy** salvo que confirmes que su última versión ya usa `/items`. Si no, haz un cliente HTTP mínimo propio con `httpx`.

## 2. Stack

- Backend: **Python + FastAPI**. Frontend: HTML + JS vanilla (o Alpine/htmx si simplifica), servido por el mismo backend. Sin build step.
- Config en `.env`: `SPOTIFY_CLIENT_ID`, `REDIRECT_URI`, `PORT=8888`.
- Arranque: `python -m app` o `uvicorn`, que abra el navegador automáticamente.
- Código conciso, sin capas innecesarias. La lógica de ordenamiento va en un módulo **puro** (sin I/O), para poder testearla.

## 3. Flujo de usuario

1. Abro `http://127.0.0.1:8888`. Si no hay token, aparece el botón "Conectar con Spotify".
2. **Lista de mis playlists** (nombre, portada, número de canciones, dueño), con búsqueda por nombre.
3. Elijo una y veo el **análisis**:
   - álbumes detectados (portada, nombre, artista, fecha, canciones presentes / `total_tracks`)
   - canciones sueltas detectadas
   - advertencias: álbumes con canciones desordenadas, álbumes partidos en bloques no contiguos, duplicados, archivos locales y episodios
4. **Panel de opciones** (sección 5). Cada cambio actualiza una **vista previa** del orden resultante, agrupada visualmente por álbum.
5. **Aplicar**, con dos destinos:
   - **Crear playlist nueva** `"<nombre> · <modo>"` (por defecto, porque es lo más seguro)
   - **Sobrescribir la original**, siempre con un backup previo (sección 7)
6. **Verificación automática** después de escribir (sección 6), con un reporte en pantalla.

## 4. Modelo: álbumes y canciones sueltas

- Agrupar los ítems por `album.id`. Dentro de cada grupo, ordenar por `(disc_number, track_number)`.
- Si las canciones de un mismo álbum aparecen en varios lugares de la playlist, se **unen** en un solo bloque.
- **Canción suelta**: pertenece a un grupo con menos de `N` canciones (configurable, por defecto `N = 3`) **o** con menos de `X%` de su `total_tracks` (configurable, por defecto 50%). Un `album_type == "single"` cuenta siempre como suelta. Mostrar el criterio en la UI y permitir marcar o desmarcar manualmente un grupo como "álbum" o "sueltas".
- Archivos locales (`is_local`) y episodios de podcast: la API no permite volver a agregar archivos locales. Opciones: dejarlos fuera con una advertencia, o (solo si se sobrescribe) explicar que se perderán. Nunca perderlos en silencio.

## 5. Opciones

### 5.1 Orden de los álbumes (principal)

- **Aleatorio**: con una semilla visible y un botón "re-shufflear". La semilla permite reproducir un orden.
  - Sub-opción: **evitar el mismo artista en álbumes consecutivos** cuando sea posible.
- **Por fecha de lanzamiento**, ascendente o descendente. Manejar `release_date_precision` (`year`, `month`, `day`): una fecha incompleta se ordena al inicio de su periodo, y los empates se rompen por artista y luego por nombre.
- **Por artista**, alfabético e insensible a tildes y mayúsculas, ignorando "The ". Dentro de cada artista, los álbumes van por fecha (asc/desc configurable). Usar el primer artista del álbum.
- Extras: por nombre de álbum, por fecha en que se agregó a la playlist (la más antigua del grupo), por duración total, e invertir el orden actual.

### 5.2 Cómo tratar las canciones sueltas

Un selector con estas opciones:

- **Bloque al final** (o al inicio), con orden interno elegible: aleatorio, por artista o el original.
- **Intercaladas**: una suelta (o `k` sueltas) entre cada par de álbumes.
- **Como unidades del shuffle**: cada suelta se trata como un "álbum de 1" y se mezcla junto con los álbumes.
- **Junto a su artista**: si existe un álbum del mismo artista, la suelta va pegada después de ese álbum; si no, va al bloque final.
- **Mover a otra playlist**: se crean `"<nombre> · sueltas"` y la principal queda solo con álbumes.
- **Excluir** de la playlist resultante (solo al crear una nueva, o con confirmación explícita).

### 5.3 Utilidades extra

- **Eliminar duplicados** (misma URI, o mismo nombre + artista + duración ±2 s, mostrados para confirmar).
- **Reordenar canciones dentro de cada álbum** sin tocar el orden de los álbumes ("arreglar orden interno").
- **Estadísticas**: duración total, número de álbumes y sueltas, artistas con más álbumes, rango de años.
- **Exportar** el orden resultante a CSV/JSON.
- (Fase 2, opcional) **Completar álbumes incompletos**: listar los faltantes usando `GET /albums/{id}/tracks` (endpoint de un solo álbum) y agregarlos si confirmo.

## 6. Verificación posterior

Después de escribir, **volver a leer la playlist desde la API** y comprobar:

1. La secuencia de URIs es exactamente igual a la esperada (mostrar un diff si no).
2. Cada álbum forma **un solo bloque contiguo**.
3. Dentro de cada bloque, `(disc_number, track_number)` es estrictamente creciente.
4. El orden de los bloques corresponde al modo elegido (por ejemplo, fechas no decrecientes en "por fecha").
5. El número de canciones es el esperado (las originales, menos las excluidas o movidas, más las agregadas).

El reporte dice ✅ o ❌ para cada chequeo. Si algo falla, ofrecer reintentar o restaurar el backup.

## 7. Escritura segura

- **Backup antes de sobrescribir**: guardar un JSON en `backups/<playlist_id>_<timestamp>.json` con las URIs originales en orden, el nombre y el `snapshot_id`.
- Sobrescribir con `PUT /playlists/{id}/items` (reemplaza con las primeras 100) y después `POST` en lotes de 100, en orden.
- Botón **"Restaurar backup"** en la vista de cada playlist que tenga backups.
- Antes de sobrescribir, comparar `snapshot_id`: si la playlist cambió desde el análisis, avisar y volver a analizar.

## 8. Tests

- Tests unitarios (pytest) del módulo puro de ordenamiento, con fixtures JSON de playlists falsas:
  - álbum con canciones desordenadas y partido en dos bloques
  - álbum con varios discos
  - fechas con distinta precisión
  - artistas con tildes y "The"
  - una mezcla con sueltas en cada modo de la sección 5.2
  - shuffle con semilla fija (determinista) y restricción de artista
- El verificador de la sección 6 también es una función pura, testeada con casos válidos e inválidos.

## 9. Criterios de aceptación

- [ ] Login con PKCE en 127.0.0.1, y el token se refresca solo.
- [ ] Lista mis playlists y analiza una de más de 500 canciones sin errores (paginación + 429).
- [ ] Los tres modos principales (aleatorio, fecha, artista) producen una vista previa correcta.
- [ ] Todas las opciones de sueltas de la sección 5.2 funcionan.
- [ ] Crear una nueva y sobrescribir funcionan, con backup y restauración.
- [ ] La verificación posterior pasa en los casos normales y detecta fallas inducidas.
- [ ] Un README con la configuración: crear la app en developer.spotify.com, poner la redirect URI y el `.env`, y cómo correrla.
