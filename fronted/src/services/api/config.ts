// The frontend host routes API path prefixes to the corresponding services.
export const API_URLS = {
  products: import.meta.env.VITE_PRODUCTS_API_URL ?? import.meta.env.VITE_PRODUCT_API_URL ?? "",
  stores: import.meta.env.VITE_STORES_API_URL ?? import.meta.env.VITE_STORE_API_URL ?? "",
  services: import.meta.env.VITE_SERVICES_API_URL ?? import.meta.env.VITE_SERVICE_API_URL ?? "",
  search: import.meta.env.VITE_SEARCH_API_URL ?? "",
  auth: import.meta.env.VITE_AUTH_API_URL ?? "",
  users: import.meta.env.VITE_USERS_API_URL ?? "",
  favorites: import.meta.env.VITE_FAVORITES_API_URL ?? "",
  cart: import.meta.env.VITE_CART_API_URL ?? "",
  comparison: import.meta.env.VITE_COMPARISON_API_URL ?? "",
};

/**
 * Obtiene y decodifica una respuesta JSON.
 * Recibe la URL y el nombre interno del servicio para conservarlo como
 * metadato del error; devuelve el cuerpo decodificado.
 */
export async function getJson<T>(url: string, apiName = "API"): Promise<T> {
  const response = await getResponse(url, apiName);
  return response.json() as Promise<T>;
}

/**
 * Obtiene una respuesta HTTP sin decodificar su cuerpo.
 * Recibe la URL y el nombre interno del servicio; devuelve la respuesta o
 * lanza un error pensado para mostrar a la persona usuaria.
 */
export async function getResponse(url: string, apiName = "API"): Promise<Response> {
  return getServiceResponse(url, apiName);
}

/**
 * Realiza una petición y convierte los fallos de red en mensajes comprensibles.
 * Recibe la URL y el nombre interno del servicio; devuelve la respuesta HTTP
 * y conserva el servicio solo como metadato, nunca en el mensaje visible.
 */
export async function fetchServiceResponse(url: string, apiName: string): Promise<Response> {
  try {
    return await fetch(url);
  } catch (error) {
    if (error instanceof TypeError) {
      const connectionError = new Error(
        "No se pudo conectar. Verifica tu conexión e inténtalo nuevamente.",
      );
      Object.defineProperty(connectionError, "cause", { value: error });
      Object.defineProperty(connectionError, "serviceName", { value: apiName });
      throw connectionError;
    }
    throw error;
  }
}

/**
 * Valida una respuesta HTTP y extrae el detalle de un problema cuando existe.
 * Recibe la URL y el nombre interno del servicio; devuelve la respuesta válida
 * y lanza errores sin exponer nombres de API ni rutas internas.
 */
export async function getServiceResponse(url: string, apiName: string): Promise<Response> {
  const response = await fetchServiceResponse(url, apiName);
  if (!response.ok) {
    let message = `No se pudo completar la solicitud (error ${response.status}).`;
    try {
      const problem = (await response.json()) as { detail?: string };
      if (problem.detail) message = problem.detail;
    } catch {
      // Retain the HTTP status when the server does not return JSON.
    }
    const requestError = new Error(message);
    Object.defineProperty(requestError, "serviceName", { value: apiName });
    throw requestError;
  }
  return response;
}

/**
 * Obtiene y decodifica el JSON de un servicio.
 * Recibe la URL y el nombre interno del servicio; devuelve el cuerpo decodificado
 * y propaga los errores con mensajes aptos para la interfaz.
 */
export function getServiceJson<T>(url: string, apiName: string): Promise<T> {
  return getServiceResponse(url, apiName).then((response) => response.json() as Promise<T>);
}
