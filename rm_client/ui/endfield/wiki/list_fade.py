"""用有序绘制指令的裁切/透明度带实现ScrollRect上下软遮罩，共用GPU和兼容路径。"""
from PySide6.QtCore import QRectF
from rm_client.ui.clickgui_gpu import GpuImage, GpuRect, GpuText, GpuUiCommand


def _with_clip(payload, clipped):
    if isinstance(payload, GpuRect):
        return GpuRect(
            payload.rect, payload.radius, payload.fill, payload.outline,
            payload.outline_width, payload.gradient, clipped, payload.clip_radius,
        )
    if isinstance(payload, GpuText):
        return GpuText(
            payload.rect, payload.text, payload.font, payload.color,
            payload.alignment, clipped, payload.shadow, payload.rotation_degrees,
            payload.render_scale, payload.rotation_origin, payload.raster_scale,
            payload.preserve_weight, payload.text_profile, payload.device_pixel_snap,
        )
    return GpuImage(
        payload.rect, payload.source, payload.tint, clipped,
        payload.nearest, payload.rotation_degrees, payload.softness_y,
    )


def fade_edges(draw_list, start, viewport, softness):
    left = viewport.left()
    top = viewport.top()
    bottom = viewport.bottom()
    width = viewport.width()
    mid_top = top + softness
    mid_bottom = bottom - softness
    mid_height = viewport.height() - 2.0 * softness
    mid_band = QRectF(left, mid_top, width, mid_height)
    steps = max(1, round(softness))
    thickness = softness / steps
    edge_bands = None
    result = []
    sequence = start

    for command in draw_list.commands[start:]:
        payload = command.payload
        rect = payload.rect
        clip = payload.clip
        rect_top = rect.top()
        rect_bottom = rect.bottom()

        if mid_height > 0.0 and rect_top >= mid_top and rect_bottom <= mid_bottom:
            clipped = mid_band if clip is None else mid_band.intersected(clip)
            if not clipped.isEmpty() and clipped.intersects(rect):
                result.append(
                    GpuUiCommand(sequence, _with_clip(payload, clipped), command.layer, command.opacity)
                )
                sequence += 1
            continue

        if mid_height > 0.0 and rect_bottom > mid_top and rect_top < mid_bottom:
            clipped = mid_band if clip is None else mid_band.intersected(clip)
            if not clipped.isEmpty() and clipped.intersects(rect):
                result.append(
                    GpuUiCommand(sequence, _with_clip(payload, clipped), command.layer, command.opacity)
                )
                sequence += 1

        if rect_top < mid_top or rect_bottom > mid_bottom:
            if edge_bands is None:
                edge_bands = []
                for index in range(steps):
                    alpha = (index + 0.5) / steps
                    top_y = top + index * thickness
                    bot_y = bottom - (index + 1) * thickness
                    edge_bands.append((top_y, top_y + thickness, QRectF(left, top_y, width, thickness), alpha))
                    edge_bands.append((bot_y, bot_y + thickness, QRectF(left, bot_y, width, thickness), alpha))
            for band_top, band_bottom, band, alpha in edge_bands:
                if rect_bottom <= band_top or rect_top >= band_bottom:
                    continue
                clipped = band if clip is None else band.intersected(clip)
                if clipped.isEmpty() or not clipped.intersects(rect):
                    continue
                result.append(
                    GpuUiCommand(
                        sequence,
                        _with_clip(payload, clipped),
                        command.layer,
                        command.opacity * alpha,
                    )
                )
                sequence += 1

    draw_list.commands[start:] = result
    if start > 0 and draw_list.commands[start - 1].sequence != start - 1:
        draw_list.commands[:] = [
            GpuUiCommand(index, item.payload, item.layer, item.opacity)
            for index, item in enumerate(draw_list.commands)
        ]
    rects = []
    texts = []
    images = []
    for item in draw_list.commands:
        payload = item.payload
        if isinstance(payload, GpuRect):
            rects.append(payload)
        elif isinstance(payload, GpuText):
            texts.append(payload)
        elif isinstance(payload, GpuImage):
            images.append(payload)
    draw_list.rects[:] = rects
    draw_list.texts[:] = texts
    draw_list.images[:] = images
