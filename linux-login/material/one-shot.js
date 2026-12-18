; if (!window.__cricutMaterialsOnce) {
    window.__cricutMaterialsOnce = true;
    setTimeout(async () => {
        const serial = "LABEL_SERIAL";
        console.info("CRICUT-MATERIALS started");
        try {
            const catalog = await this.getResolvedMachineMaterialSettings(serial);
            await this.storeMachineMaterialSettingsOffline(serial, catalog, undefined, false);
        } catch {
            console.info("CRICUT-MATERIALS failed");
        }
    }, 3200);
}
