/**
 * Порядок всех стилей кабинета и админки в одном месте. Экраны приходят отдельными файлами (screenLoad.ts), а стили одним: без этого
 * списка порядок правил зависел бы от нарезки кода, и общий стиль мог бы перебить стиль экрана. Новый файл стилей впиши сюда:
 * сборку, где порядок другой, не пропускает scripts/check-bundle.mjs.
 */
import "../screens/Settings.css";
import "../screens/connections-screen.css";
import "./ai.css";
import "./analytics.css";
import "./articles.css";
import "./company.css";
import "../screens/SiteConnections.css";
import "./v10-home.css";
import "../screens/MySites.css";
import "../screens/SiteReport.css";
import "./home.css";
import "./v10-nav.css";
import "./password.css";
import "../styles.css";
import "./v10.css";
import "./one-look.css";
import "./finance.css";
import "./clients.css";
import "../admin/AiProbe.css";
import "../admin/v10-business.css";
import "../admin/clients/ClientAsks.css";
import "../admin/clients/ClientPlaces.css";
import "../admin/LeadsBoard.css";
import "../admin/Sales.css";
