# SOLOServis Frontend

Aplicación web de SOLOServis para explorar y comparar productos, servicios y
tiendas, además de gestionar la cuenta, favoritos, historial y carrito. Está
construida con React 19, TypeScript 5.9, Vite 8, Tailwind CSS 4 y Recharts.
Consume las APIs REST del proyecto y no accede directamente a PostgreSQL.

## Requisitos

- Node.js compatible con Vite 8.
- pnpm `11.24.0`, declarado en `package.json`.
- Las APIs requeridas disponibles para las funciones que cargan o persisten datos.

Desde la raíz del repositorio puede instalarse y ejecutarse con:

```powershell
cd fronted
pnpm install
pnpm dev
```

El servidor escucha en `http://localhost:8443`. El puerto puede reemplazarse con
la variable `PORT`. Vite usa `strictPort: true`, por lo que no selecciona otro
puerto automáticamente cuando el configurado está ocupado.

Para la versión de producción:

```powershell
cd fronted
pnpm build
pnpm preview
```

`pnpm preview` solo sirve el build y no incluye el proxy de APIs de `pnpm dev`.
Para probar producción con datos, usa el gateway del proyecto o configura las
URLs `VITE_*` y el CORS correspondiente.

## Arquitectura

La aplicación usa una composición central en `src/App.tsx`, navegación basada en
`history.pushState` y `popstate`, componentes de página en `src/pages/`, tipos
compartidos en `src/types.ts` y clientes HTTP en `src/services/api/`.

- `src/main.tsx` monta React y carga los estilos globales.
- `src/App.tsx` conserva estado compartido y conecta autenticación, favoritos,
  comparación, historial y carrito.
- `src/pages/` contiene las vistas funcionales.
- `src/components/` contiene encabezado, pie, tarjetas y controles reutilizables.
- `src/services/api/config.ts` concentra las URLs base de las APIs.
- `src/services/api/personalization.ts` contiene autenticación y persistencia
  personalizada de favoritos, historial, carrito y comparaciones.
- `src/services/pageRouting.ts` serializa y restaura vistas en la URL o mediante
  `history.state`.
- `src/hooks/` contiene persistencia auxiliar con `sessionStorage`.
- `vite.config.ts` también conserva la integración de Figma Make; la
  configuración pública del sitio está en `.figma/make/site.json`.

El alias `@` apunta a `src/`, definido en `vite.config.ts`.

## Desarrollo local

Si no se configuran variables `VITE_*`, las solicitudes relativas pasan por el
proxy de Vite:

| Prefijo                                           | Puerto local |
| ------------------------------------------------- | -----------: |
| `/products`, `/product-categories`, `/categories` |         8081 |
| `/stores`                                         |         8082 |
| `/services`                                       |         8083 |
| `/users`                                          |         8084 |
| `/search`                                         |         8086 |
| `/comparisons`                                    |         8087 |
| `/auth`                                           |         8088 |
| `/favorites`                                      |         8089 |
| `/cart`                                           |         8090 |
| `/reviews`                                        |         8091 |
| `/watchlist`                                      |         8092 |

## Funcionalidades implementadas

### Inicio y navegación

- Inicio con productos destacados, productos populares en un carrusel,
  categorías de productos y servicios, y tarjetas de servicios.
- Accesos principales a productos, servicios y tiendas; buscador de productos
  en el encabezado y navegación adaptable a pantallas pequeñas.
- Navegación con historial del navegador: las páginas se representan en la URL
  con parámetros y responden a Atrás/Adelante.
- Preferencia de tema claro u oscuro.
- Navegación a catálogo de categorías de productos y servicios.

### Productos

- Exploración por categorías y subcategorías.
- Búsqueda con filtros de precio, marca, tienda, atributos y disponibilidad;
  ordenamiento y paginación.
- Página de detalle con imágenes, descripción, especificaciones, calificación,
  reseñas, historial de precios y ofertas por tienda.
- La ficha de producto (`ProductDetailPage`) arma las especificaciones desde
  `attributes`, porque el campo `specs` llega vacío; si la oferta no trae
  imagen, muestra «Sin imagen».
- Acciones para marcar favoritos, agregar al carrito o seleccionar para
  comparar.
- Comparación de hasta tres productos de categorías iguales o compatibles.
  Presenta las especificaciones en paralelo, resalta las características más
  beneficiosas y permite abrir la comparación de ofertas de un producto.
- Si una tienda tiene varias ofertas del mismo producto, solo se muestra la más
  reciente según `lastUpdated`.

### Comparación de ofertas

- Compara ofertas del mismo producto entre tiendas y puede mostrar el costo de
  envío junto con el precio.
- Solo considera para destacar un mejor precio las ofertas disponibles, con
  precio finito y positivo, y moneda compatible (CLP).
- Requiere al menos dos ofertas válidas para habilitar la comparación. Si falta
  un costo de envío necesario para calcular el total, no destaca una mejor
  oferta por total.
- No convierte monedas ni unidades de presentación. Las unidades no
  comparables se indican en la comparación de productos.
- Muestra garantía, disponibilidad y ventajas relevantes de cada oferta.
- La vista se restaura desde `sessionStorage`; por ahora no es portable a otra
  pestaña y dos comparaciones del mismo producto se sobrescriben.

### Servicios

- Exploración por categorías y búsqueda de servicios.
- Filtros de precio, proveedor, especificaciones y disponibilidad, además de
  ordenamiento y paginación.
- Página de detalle con información del proveedor, precio y periodo de cobro,
  especificaciones, beneficios, cobertura e historial de precios.
- Botón «Ver en la tienda» sobre «Agregar al carrito» cuando `Service.serviceUrl` es
  una URL HTTP o HTTPS válida. Abre el sitio externo en una pestaña nueva con
  `rel="noopener noreferrer"`; si no hay URL válida, el botón se omite.
- Favoritos, selección para comparar y agregado al carrito.
- Comparación de hasta tres servicios de categorías iguales o compatibles.

### Tiendas

- Listado de tiendas con búsqueda por nombre o proveedor.
- Detalle de tienda con información, ubicaciones y productos publicados.
- Desde los productos de una tienda se puede abrir el detalle, marcar favoritos,
  comparar productos o agregarlos al carrito.
- Los logos usan la información de la tienda; si no hay un logo utilizable, la
  interfaz intenta mostrar el favicon y luego las iniciales.

### Cuenta, favoritos e historial

- Registro, inicio y cierre de sesión.
- Perfil, favoritos e historial de búsquedas de productos y servicios.
- Los favoritos y el historial requieren una sesión autenticada y se cargan
  desde el backend.
- El access token se mantiene en memoria y el refresh token en una cookie
  `httpOnly`; ninguno se guarda en `localStorage`.
- Al cargar la página se intenta restaurar la sesión con `POST /auth/refresh`.
  Si una API responde 401, se refresca la sesión y se repite la petición una vez.
- Los errores de conexión o persistencia se informan en la interfaz. Para
  probar la persistencia desde una IP de LAN se requiere HTTPS local.

### Carrito

- Admite productos y servicios; permite cambiar cantidades y quitar elementos.
- En modo invitado, el carrito se guarda localmente. Al iniciar sesión, los
  elementos locales se sincronizan con el carrito de la cuenta.
- Con sesión, las operaciones se guardan mediante la API de carrito.
- El resumen separa los productos por tienda y presenta totales cuando los
  precios y monedas son válidos.
- El frontend no procesa pagos ni completa una compra.

## Funcionamiento y persistencia

- `App.tsx` mantiene el estado compartido de navegación, sesión, favoritos,
  comparaciones y carrito, y conecta las páginas con las acciones de la API.
- La navegación usa `history.pushState` y `popstate`; los parámetros de página
  permiten compartir o restaurar vistas compatibles.
- Se utiliza `localStorage` para preferencias (tema y tamaño de página),
  selecciones de comparación y carrito de invitado. La sesión no se guarda ahí.
- Los filtros de búsqueda se guardan en `sessionStorage` por contexto de
  búsqueda y se validan al restaurarse.
- Los datos recibidos se convierten a los tipos usados por la interfaz. Los
  precios nulos o inválidos se mantienen como no disponibles en vez de usarse
  para calcular el mejor precio.
- Las respuestas de error de las APIs se muestran en la interfaz; cuando una
  respuesta sigue el formato problem+json se utiliza su detalle.

## APIs y configuración

Las URLs base se pueden establecer como variables de entorno `VITE_*`. Si no
se establecen, se usan rutas relativas al mismo origen, normalmente servidas
por el proxy de desarrollo o por el enrutamiento del entorno desplegado.

| Variable                  | Alias compatible       | API                    |
| ------------------------- | ---------------------- | ---------------------- |
| `VITE_PRODUCTS_API_URL`   | `VITE_PRODUCT_API_URL` | Productos y categorías |
| `VITE_STORES_API_URL`     | `VITE_STORE_API_URL`   | Tiendas                |
| `VITE_SERVICES_API_URL`   | `VITE_SERVICE_API_URL` | Servicios              |
| `VITE_USERS_API_URL`      | —                      | Perfil y avatar        |
| `VITE_SEARCH_API_URL`     | —                      | Búsqueda e historial   |
| `VITE_AUTH_API_URL`       | —                      | Autenticación          |
| `VITE_FAVORITES_API_URL`  | —                      | Favoritos              |
| `VITE_CART_API_URL`       | —                      | Carrito                |
| `VITE_COMPARISON_API_URL` | —                      | Comparaciones          |

El módulo `src/services/api/` concentra las solicitudes HTTP y la adaptación de
respuestas al modelo del frontend. En producción, configura el proxy del
servidor web para dirigir cada prefijo a la API correspondiente. Los valores
`VITE_*` quedan incluidos en el bundle del navegador: solo deben contener URLs
públicas, nunca tokens ni contraseñas.

## Estructura del código

```text
src/
  App.tsx                  Estado compartido, navegación y composición de vistas
  pages/                   Inicio, búsqueda, detalle y comparación
                           de productos/servicios, tiendas y cuenta
  components/              Encabezado, tarjetas, controles y componentes comunes
  services/api/             Clientes HTTP, mapeadores y persistencia remota
  services/pageRouting.ts   Serialización y restauración de páginas en la URL
  services/utils/           Validaciones y utilidades compartidas
  hooks/                    Hooks de persistencia del estado de página
  constants/                Catálogo, categorías y textos comunes
  types.ts                  Tipos compartidos de dominio y navegación
```

## Comprobaciones

```powershell
pnpm format          # Aplicar oxfmt
pnpm format:check    # Verificar formato
pnpm lint            # ESLint
pnpm build           # Compilar para producción
pnpm audit           # Revisar dependencias
pnpm check           # Formato, lint, build y audit
pnpm exec tsc -b     # Verificación de TypeScript
```

No hay una suite de pruebas automatizadas del frontend configurada actualmente.

Estado de la revisión realizada:

- `pnpm check`: pasa, incluyendo formato, lint, build y auditoría sin
  vulnerabilidades.
- `pnpm exec tsc -b`: falla con dos errores preexistentes en
  `ProductCategoriesPage.tsx:358` (`count` sobre un tipo `never`) y
  `SearchResultsPage.tsx:595` (`value` puede ser `null`).
- El build muestra una advertencia por el uso de `__dirname` y una importación
  JSON sin atributos en `vite.config.ts`; no impide compilar con la
  configuración actual.
- El bundle principal supera el umbral visual de advertencia de 500 kB de Vite.
  Es una advertencia de tamaño, no un error de compilación.

## Pendientes detectados en la revisión

- La paginación de `src/components/common/ui.tsx` solo genera las páginas 1–7.
- La fusión del carrito invitado con la cuenta puede perder cantidades.
- `getServices()` devuelve el JSON crudo sin aplicar el adaptador disponible.
- `resetFilters` puede conservar filtros previos al abrir una búsqueda desde el
  catálogo.
- Si logout falla por red, la sesión puede restaurarse al recargar.
- Algunas escrituras a `localStorage` no están protegidas contra cuota llena o
  almacenamiento bloqueado.
- Las tarjetas y los diálogos móviles tienen pendientes de accesibilidad por
  teclado y gestión de foco.
- El pie muestra la marca «compareya» y varios botones no tienen acción.

## Alcance no implementado

Aunque existen APIs relacionadas, este frontend todavía no incluye pantallas
para seguimiento de precios (watchlist) ni notificaciones. Existen
`src/services/api/product-write.ts` y `DynamicProductForm`, pero no hay una ruta
de administración conectada.
