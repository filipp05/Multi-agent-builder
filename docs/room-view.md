# Просмотр комнаты в Studio

Клиентский модуль [room.js](../app/studio/web/room.js) строит открытую 3D-сцену из размеров комнаты и параметров оформления. Локальная библиотека [Three.js](../app/studio/web/vendor/three.js) включена в поставку с [лицензией MIT](../app/studio/web/vendor/THREE-LICENSE). Среде выполнения не нужны npm, сторонние домены, API модели или сетевые разрешения.

## Подключение

Загрузите `vendor/three.js`, затем `room.js` как обычные скрипты. Вызовите метод после создания DOM-контейнера, у которого задана высота. Рекомендуемая высота от 300 пикселей. Код не изменяет другие элементы контейнера.

```js
const view = window.mountRoom(container, {
  length: 5, width: 4, height: 2.7,
  wall: '#969e7e', floor: '#d7ad79', sofa: '#e8ded0',
  layout: 'straight', wallpaper: false, furniture: true, kind: 'living'
})
const reference = view.snapshot()
view.dispose()
```

- Входные размеры заданы в метрах. Стена с акцентом идёт вдоль `length`. При выборе обоев главной становится длинная стена по правилам витрины. Цвета принимаются только в формате `#RRGGBB`. Предусмотрены `straight` и `diagonal`, гостиная `living` и спальня `bedroom`. Передача `furniture: false` скрывает мебель, ковёр, светильник и картину.
- После изменения данных вызовите `mountRoom` снова. Предыдущее представление того же контейнера освобождается автоматически. При удалении контейнера вызывайте `dispose()`, чтобы отключить слушатели, наблюдатель размеров и освободить GPU. Повторный вызов безопасен.
- `snapshot()` возвращает PNG текущей камеры в виде строки data URL. Поле пригодно как опциональный визуальный референс для генерации иллюстрации. После удаления, при нулевом размере и в SVG-режиме возвращается `null`. Включать большую строку PNG в описание сцены, лог чата или текстовый запрос к модели не нужно.
- При отказе WebGL2 или потере контекста остаётся SVG-проекция. Режим определяет атрибут `data-room-mode` со значением `webgl` или `svg`. Оба режима поддерживают поворот мышью или одним пальцем, масштабирование колесом или двумя пальцами, стрелки и клавиши `+`, `-`, `0`. Кнопка с домиком возвращает исходный ракурс. В неподвижной сцене нет непрерывного цикла анимации.
- Для MCP App используйте обе библиотеки локально в HTML-ресурсе в том же порядке и передавайте только поля сцены. Упаковка не требует внешней сети. Если ограничение на размер вложения включает и изображения, загружайте иллюстрации отдельно.

## Ограничения

Мебель, текстуры, рисунок обоев, освещение и композиция условны. При недостатке места мебель масштабируется, чтобы оставаться в границах сцены. Визуализация не подтверждает, что конкретный товар поместится, совпадает с цветом на экране или включён в смету. Приложение хранит суммарную площадь проёмов. Без координат сцена не добавляет окна и двери. Рендер отделён от расчёта материалов и стоимости. При вращении две ближайшие стены скрываются для обзора комнаты. Система координат правая, ось Y направлена вверх. Камера ортографическая.

## Проверка и пересборка

```bash
python -m pytest -q tests/studio/test_room_browser.py tests/studio/test_widget.py
```

Тесты используют Chromium через Playwright с программным WebGL2. Во время проверок запреты на сетевые запросы действуют и для SVG. Окружение устанавливается по общей инструкции репозитория.

Для воспроизведения локальной сборки выполните команды из корня репозитория. Пересборка нужна только при обновлении библиотеки или списка экспортов.

```bash
mkdir -p .scratch/scene
cd .scratch/scene
npm install --ignore-scripts --no-audit --no-fund --save-exact three@0.180.0 esbuild@0.25.11
cat > room-entry.js <<'ENTRY'
export {WebGLRenderer, Scene, Group, OrthographicCamera, Mesh, MeshStandardMaterial, MeshBasicMaterial, Color, Vector3, PlaneGeometry, BoxGeometry, CylinderGeometry, SphereGeometry, CanvasTexture, SRGBColorSpace, RepeatWrapping, HemisphereLight, DirectionalLight, PCFSoftShadowMap} from 'three';
export { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
ENTRY
node_modules/.bin/esbuild room-entry.js --bundle --target=es2020 --format=iife --global-name=RoomThree --minify --legal-comments=none --outfile=bundle.js
cp node_modules/three/LICENSE ../../app/studio/web/vendor/THREE-LICENSE
python3 -c 'from pathlib import Path; b=Path("bundle.js").read_text(); assert "</script" not in b.lower(); Path("../../app/studio/web/vendor/three.js").write_text("/*! Three.js r180 including RoundedBoxGeometry\n"+Path("node_modules/three/LICENSE").read_text()+"*/\n"+b)'
wc -c ../../app/studio/web/vendor/three.js
grep -A4 '"node_modules/three"' package-lock.json
```

Проверенная сборка для Three.js 0.180.0 и esbuild 0.25.11 на Node.js 25.8.0 даёт SHA-256 `60125513a755e1171b9c2d2a6e48c33f8a84394fb4ce2893697ad234e573bad5`. Версия закреплена, в собранном файле сохранена лицензия. Помещать в Git папку установки npm не нужно.

## Просмотр из LibreChat

[Виджет](../app/studio/web/widget.html) использует [протокол MCP Apps](https://apps.extensions.modelcontextprotocol.io/api/documents/overview.html) версии 2026-01-26. После открытия он принимает снимок комнаты из сообщения хоста. В «Визуализации» можно переключать 3D и иллюстрацию. В «Плане» собраны смета, покупки, аудит и календарь, а этапы расчёта открываются в технических подробностях. Только готовая иллюстрация запрашивает PNG через resources/read. Из предупреждения о просрочке можно перейти к сравнению замен или изменению даты в календаре. Введённую дату виджет передаёт в чат через ui/message с подтверждением LibreChat, после чего прораб пересчитывает график и показывает свежую карточку.

Проверки в test_widget.py используют итоговую серверную сборку HTML в изолированном iframe и имитацию хоста. Реальная установка LibreChat дополнительно требует проверки в том числе разрешений на загрузку изображений, политики sandbox и размера ответа с PNG.
