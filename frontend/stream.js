class CameraWorkbench {
    constructor() {
        this.apiUrl = window.location.protocol + '//' + window.location.hostname + ':5000';
        this.ui = Object.fromEntries(Array.from(document.querySelectorAll('[id]'), element => [element.id, element]));
        this.frames = [];
        this.excluded = new Set();
        this.cameraFrame = 0;
        this.framesReady = false;
        this.focusPending = true;

        const ui = this.ui;
        ui.retryCamera.addEventListener('click', () => this.connectCamera());
        ui.zoomIn.addEventListener('click', () => this.zoom.scale(1 / 1.25));
        ui.zoomOut.addEventListener('click', () => this.zoom.scale(1.25));
        ui.zoomReset.addEventListener('click', () => this.zoom.reset());
        ui.checkFocusBtn?.addEventListener('click', () => this.inspect(false));
        ui.captureBtn.addEventListener('click', () => this.inspect(true));
        ui.stream.addEventListener('error', () => this.cameraOffline());
        ui.focusSettings.addEventListener('submit', event => {
            event.preventDefault();
            this.saveFocusSettings('/focus/threshold', { base_threshold: ui.baseThreshold.valueAsNumber });
        });
        ui.autoFocusMode?.addEventListener('change', () => {
            this.saveFocusSettings('/focus/mode', { auto_mode: ui.autoFocusMode.checked });
        });
        ui.autoThresholdMode?.addEventListener('change', () => {
            this.saveFocusSettings('/focus/threshold', { auto_threshold: ui.autoThresholdMode.checked });
        });
        ui.toStitch?.addEventListener('click', event => {
            if (ui.toStitch.getAttribute('aria-disabled') === 'true') event.preventDefault();
        });
        ui.stitchForm?.addEventListener('submit', event => {
            event.preventDefault();
            this.stitch();
        });
        ui.clearFrames.addEventListener('click', () => {
            if (window.confirm('Удалить все кадры из подборки?')) this.removeFrames();
        });

        this.connectCamera();
        this.loadFrames();
        this.loadFocusSettings().catch(error => { ui.cameraMessage.textContent = error.message; });
        setInterval(() => this.pollFocus(), 700);
    }

    async request(path, method = 'GET', body) {
        const options = { method, cache: 'no-store' };
        if (body !== undefined) {
            options.headers = { 'Content-Type': 'application/json' };
            options.body = JSON.stringify(body);
        }
        const response = await fetch(this.apiUrl + path, options);
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Ошибка связи с камерой');
        return data;
    }

    async connectCamera() {
        const ui = this.ui;
        ui.retryCamera.hidden = true;
        ui.cameraState.textContent = 'Подключение…';
        try {
            const { dimensions, zoom_area: area } = await this.request('/health');
            if (this.zoom) {
                const { width, height } = dimensions;
                this.zoom.state = { x: 0, y: 0, w: width, h: height, ...area, imgW: width, imgH: height };
                this.zoom.confirmed = { ...this.zoom.state };
            } else {
                this.zoom = new StreamZoom(ui.stream, this.apiUrl, dimensions, area, (busy, error) => {
                    this.cameraFrame++;
                    this.zoomBusy = busy;
                    this.focusPending = true;
                    this.zoomLabel();
                    this.showFocus();
                    ui.cameraMessage.textContent = error || '';
                    this.updateButtons();
                });
            }
            this.cameraReady = true;
            this.zoomLabel();
            ui.stream.src = this.apiUrl + '/stream?t=' + Date.now();
            ui.stream.hidden = false;
            ui.cameraState.textContent = 'Подключена';
            ui.cameraMessage.textContent = '';
            this.updateButtons();
        } catch {
            this.cameraOffline();
        }
    }

    cameraOffline() {
        this.cameraFrame++;
        this.cameraReady = false;
        this.focusPending = true;
        this.ui.stream.hidden = true;
        this.ui.retryCamera.hidden = false;
        this.ui.cameraState.textContent = 'Недоступна';
        this.showFocus();
        this.updateButtons();
    }

    zoomLabel() {
        const { imgW, w } = this.zoom.state;
        this.ui.zoomLevel.textContent = (imgW / w).toLocaleString('ru', { minimumFractionDigits: 1, maximumFractionDigits: 1 }) + '×';
    }

    updateButtons() {
        const ui = this.ui;
        const cameraAvailable = this.cameraReady && !this.inspecting;
        for (const button of [ui.zoomIn, ui.zoomOut, ui.zoomReset]) button.disabled = !cameraAvailable;
        const focusAvailable = cameraAvailable && !this.zoomBusy && !this.settingsBusy;
        if (ui.checkFocusBtn) ui.checkFocusBtn.disabled = !focusAvailable;
        ui.captureBtn.disabled = !focusAvailable || this.focusPending || !this.framesReady || this.editingFrames;
        if (this.zoom) this.zoom.locked = !cameraAvailable;
        ui.clearFrames.disabled = !this.frames.length || this.inspecting || this.editingFrames;
        if (ui.stitchBtn) ui.stitchBtn.disabled = this.stitching || this.editingFrames || this.selectedFrames().length < 2;
    }

    showFocus(focused, variance, threshold, calibrating = false) {
        const ui = this.ui;
        ui.focusStatus.textContent = calibrating ? 'Настраивается автопорог' :
            focused === undefined ? 'Резкость не проверена' : focused ? 'Резко' : 'Размыто';
        ui.focusStatus.dataset.focus = calibrating || focused === undefined ? '' : String(focused);
        ui.variance.textContent = variance === undefined ? '—' : variance.toFixed(2);
        ui.threshold.textContent = threshold == null ? '—' : threshold.toFixed(2);
    }

    async inspect(capture) {
        this.inspecting = true;
        this.cameraFrame++;
        this.updateButtons();
        const ui = this.ui;
        ui.cameraMessage.textContent = capture ? 'Съёмка…' : 'Проверка…';
        try {
            const data = await this.request(capture ? '/capture' : '/focus/check', 'POST');
            if (capture) {
                const accepted = data.status === 'success';
                const calibrating = data.reason === 'calibrating';
                this.showFocus(accepted, data.variance, data.threshold, calibrating);
                if (accepted) {
                    this.frames.push(data.frame_id);
                    this.renderFrames();
                }
                ui.cameraMessage.textContent = accepted ? 'Кадр добавлен в подборку.' :
                    calibrating ? 'Подождите, пока рассчитается автопорог.' : 'Кадр размыт. Поправьте фокус и снимите ещё раз.';
            } else {
                this.showFocus(data.is_focused, data.variance, data.adaptive_threshold, data.calibrating);
                ui.cameraMessage.textContent = '';
            }
        } catch (error) {
            this.showFocus();
            ui.cameraMessage.textContent = error.message;
        } finally {
            this.inspecting = false;
            this.updateButtons();
        }
    }

    async loadFocusSettings() {
        const [config, mode] = await Promise.all([
            this.request('/focus/threshold'),
            this.ui.autoFocusMode ? this.request('/focus/mode') : null
        ]);
        if (mode) this.ui.autoFocusMode.checked = mode.auto_mode;
        this.autoThreshold = config.auto_threshold;
        if (this.ui.autoThresholdMode) this.ui.autoThresholdMode.checked = config.auto_threshold;
        this.ui.baseThreshold.value = config.base_threshold;
        this.setSettingsBusy(false);
    }

    setSettingsBusy(busy) {
        this.settingsBusy = busy;
        for (const input of [this.ui.autoFocusMode, this.ui.autoThresholdMode]) {
            if (input) input.disabled = busy;
        }
        this.ui.baseThreshold.disabled = busy || this.ui.autoThresholdMode?.checked === true;
        this.ui.applyThreshold.disabled = this.ui.baseThreshold.disabled;
        this.updateButtons();
    }

    async saveFocusSettings(path, body) {
        this.setSettingsBusy(true);
        this.cameraFrame++;
        this.focusPending = true;
        try {
            await this.request(path, 'POST', body);
            this.showFocus();
            this.ui.cameraMessage.textContent = 'Настройки применены.';
        } catch (error) {
            this.ui.cameraMessage.textContent = error.message;
        } finally {
            try {
                await this.loadFocusSettings();
            } catch (error) {
                this.setSettingsBusy(false);
                this.ui.cameraMessage.textContent = error.message;
            }
        }
    }

    async pollFocus() {
        if (!this.cameraReady || this.zoomBusy || this.inspecting || this.settingsBusy || this.polling) return;
        this.polling = true;
        const frame = this.cameraFrame;
        try {
            const data = await this.request('/metrics');
            if (frame !== this.cameraFrame) return;
            this.focusPending = data.calibrating || !data.history_size;
            if (data.auto_threshold !== this.autoThreshold && this.ui.autoThresholdMode) {
                this.autoThreshold = data.auto_threshold;
                this.ui.autoThresholdMode.checked = data.auto_threshold;
                this.setSettingsBusy(false);
            }
            this.showFocus(data.history_size ? data.is_focused : undefined,
                data.history_size ? data.current_variance : undefined, data.adaptive_threshold, data.calibrating);
            this.updateButtons();
        } catch {
            if (frame === this.cameraFrame) {
                this.focusPending = true;
                this.showFocus();
                this.updateButtons();
            }
        } finally {
            this.polling = false;
        }
    }

    async loadFrames() {
        try {
            const data = await this.request('/frames');
            const present = new Set(data.frame_ids);
            this.frames = this.frames.filter(id => present.has(id));
            const listed = new Set(this.frames);
            this.frames.push(...data.frame_ids.filter(id => !listed.has(id)));
            this.excluded = new Set([...this.excluded].filter(id => present.has(id)));
            this.framesReady = true;
            this.renderFrames();
        } catch (error) {
            this.ui.emptyFrames.textContent = error.message;
        }
    }

    selectedFrames() {
        return this.frames.filter(id => !this.excluded.has(id));
    }

    frameButton(label, description, onClick, disabled = false) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn frame-button';
        button.textContent = label;
        button.title = description;
        button.setAttribute('aria-label', description);
        button.disabled = disabled;
        button.addEventListener('click', onClick);
        return button;
    }

    renderFrames() {
        const ui = this.ui;
        const cards = this.frames.map((id, index) => {
            const card = document.createElement('li');
            const preview = document.createElement('a');
            preview.href = this.apiUrl + '/frames/' + id;
            preview.target = '_blank';
            preview.rel = 'noopener';
            const img = document.createElement('img');
            img.alt = 'Открыть кадр ' + (index + 1);
            img.src = preview.href + '?thumbnail=1';
            img.loading = 'lazy';
            preview.append(img);
            card.append(preview);

            const controls = document.createElement('div');
            controls.className = 'frame-controls';
            const label = document.createElement('label');
            label.textContent = 'Кадр ' + (index + 1);
            if (ui.stitchBtn) {
                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.checked = !this.excluded.has(id);
                checkbox.setAttribute('aria-label', 'Включить кадр ' + (index + 1) + ' в склейку');
                checkbox.addEventListener('change', () => {
                    if (checkbox.checked) this.excluded.delete(id);
                    else this.excluded.add(id);
                    this.updateFrameCount();
                    this.updateButtons();
                });
                label.prepend(checkbox);
            }
            controls.append(label);
            if (ui.stitchBtn) {
                controls.append(
                    this.frameButton('←', 'Переместить кадр раньше', () => this.moveFrame(index, -1), index === 0),
                    this.frameButton('→', 'Переместить кадр позже', () => this.moveFrame(index, 1), index === this.frames.length - 1)
                );
            }
            controls.append(this.frameButton('×', 'Удалить кадр ' + (index + 1), () => this.removeFrames(id)));
            card.append(controls);
            return card;
        });
        ui.frameList.replaceChildren(...cards);
        ui.emptyFrames.hidden = Boolean(this.frames.length);
        ui.emptyFrames.textContent = 'Снимите первый кадр, чтобы начать подборку.';
        this.updateFrameCount();
        this.updateButtons();
    }

    updateFrameCount() {
        const ui = this.ui;
        ui.frameCount.textContent = ui.stitchBtn ? this.selectedFrames().length + ' из ' + this.frames.length : this.frames.length;
        if (ui.toStitch) {
            ui.toStitch.textContent = 'К склейке · ' + this.frames.length;
            ui.toStitch.setAttribute('aria-disabled', String(this.frames.length < 2));
        }
    }

    moveFrame(index, offset) {
        const next = index + offset;
        [this.frames[index], this.frames[next]] = [this.frames[next], this.frames[index]];
        this.renderFrames();
        this.ui.frameList.children[next]?.querySelector('a').focus();
    }

    async removeFrames(id) {
        if (this.editingFrames || this.inspecting) return;
        this.editingFrames = true;
        this.updateButtons();
        try {
            if (id) {
                await this.request('/frames/' + id, 'DELETE');
                this.frames = this.frames.filter(frame => frame !== id);
                this.excluded.delete(id);
            } else {
                await this.request('/clear', 'POST');
                this.frames = [];
                this.excluded.clear();
            }
            this.ui.frameMessage.textContent = id ? 'Кадр удалён.' : 'Подборка очищена.';
            this.renderFrames();
        } catch (error) {
            this.ui.frameMessage.textContent = error.message;
        } finally {
            this.editingFrames = false;
            this.updateButtons();
        }
    }

    async stitch() {
        const ui = this.ui;
        const frameIds = this.selectedFrames();
        if (this.stitching || frameIds.length < 2) return;
        this.stitching = true;
        this.updateButtons();
        ui.stitchedResult.hidden = true;
        ui.downloadResult.hidden = true;
        ui.stitchMessage.textContent = 'Склейка…';
        try {
            const data = await this.request('/stitch', 'POST', { frame_ids: frameIds });
            const image = this.apiUrl + '/stitched/' + encodeURIComponent(data.filename);
            ui.stitchedResult.src = image;
            ui.stitchedResult.hidden = false;
            ui.downloadResult.href = image + '?download=1';
            ui.downloadResult.hidden = false;
            ui.stitchMessage.textContent = 'Обработано кадров: ' + data.count + '.';
        } catch (error) {
            ui.stitchMessage.textContent = error.message;
        } finally {
            this.stitching = false;
            this.updateButtons();
        }
    }
}

new CameraWorkbench();
