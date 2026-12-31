import io
import os
import time
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed

from PIL import Image, PdfParser

from core.cancellation import check_cancelled
from core.utils.atomic_output import atomic_output


class ImageToPdfConverter:
    _EXIF_ORIENTATION_TAG = 274
    _STANDARD_YCBCR_COMPONENT_IDS = (1, 2, 3)
    _UNSUPPORTED_JPEG_MARKERS = frozenset(
        {
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCC,
            0xCD,
            0xCE,
            0xCF,
        }
    )

    @staticmethod
    def _resolve_worker_count(task_count: int, max_workers=None) -> int:
        if task_count <= 1:
            return 1
        if max_workers is None:
            budget = max(1, min(4, os.cpu_count() or 1))
        else:
            budget = max(1, int(max_workers))
        return min(task_count, budget)

    def convert(
        self,
        image_paths,
        output_path,
        merge=True,
        *,
        on_log=None,
        on_finished=None,
        max_workers=None,
        should_cancel=None,
    ):
        """
        将图片转换为 PDF
        :param image_paths: 图片路径列表
        :param output_path: 输出路径（如果是合并模式则是文件路径，否则是目录路径）
        :param merge: 是否合并为一个 PDF
        """

        def log(msg):
            if on_log:
                on_log(msg)

        def finished(ok, msg):
            if on_finished:
                on_finished(ok, msg)

        try:
            if not image_paths:
                finished(False, "没有输入文件")
                return

            check_cancelled(should_cancel)

            if merge:
                self._convert_merge(
                    image_paths,
                    output_path,
                    on_log,
                    on_finished,
                    max_workers=max_workers,
                    should_cancel=should_cancel,
                )
            else:
                self._convert_single(
                    image_paths,
                    output_path,
                    on_log,
                    on_finished,
                    max_workers=max_workers,
                    should_cancel=should_cancel,
                )

        except CancelledError:
            log("转换已取消")
            finished(False, "转换已取消")
        except Exception as e:
            error_msg = f"转换失败: {str(e)}"
            log(error_msg)
            finished(False, str(e))

    @staticmethod
    def _prepare_rgb_image(img, *, copy_rgb=False):
        # 转换颜色模式，PDF 不支持透明通道，需要白底合成
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            source_img = img.convert('RGBA') if img.mode == 'P' else img
            try:
                background = Image.new('RGB', source_img.size, (255, 255, 255))
                mask = source_img.getchannel('A') if 'A' in source_img.getbands() else None
                background.paste(source_img, mask=mask)
                return background
            finally:
                if source_img is not img:
                    source_img.close()
        if img.mode != 'RGB':
            return img.convert('RGB')
        return img.copy() if copy_rgb else img

    @classmethod
    def _can_passthrough_jpeg_header(cls, img) -> bool:
        """仅检查头部元数据，判断是否满足基线 RGB JPEG 直通条件（不触发像素解码）。"""
        if img.format != "JPEG" or img.mode != "RGB":
            return False
        if img.info.get("progressive") or img.info.get("progression"):
            return False
        adobe_transform = img.info.get("adobe_transform")
        if adobe_transform is not None and adobe_transform != 1:
            return False
        try:
            orientation = img.getexif().get(cls._EXIF_ORIENTATION_TAG)
        except Exception:
            return False
        return orientation in (None, 1)

    @classmethod
    def _sanitize_baseline_rgb_jpeg_bytes(cls, data: bytes, expected_size=None):
        """严格校验基线 8-bit 3 通道 YCbCr JPEG，并在零解码前提下剥离非必要元数据段。

        校验通过时返回剥离 EXIF/XMP/APP2/COM 等元数据段后的纯净 JPEG 字节流
        （若原流不含可剥离元数据段则直接返回原始 bytes）；校验失败返回 None。
        """
        length = len(data)
        if length < 4 or data[:2] != b"\xff\xd8" or data[-2:] != b"\xff\xd9":
            return None

        pos = 2
        has_sof0 = False
        has_sos = False
        stripped = False
        kept_spans = [(0, 2)]

        while pos < length:
            seg_start = pos
            if data[pos] != 0xFF:
                return None
            while pos < length and data[pos] == 0xFF:
                pos += 1
            if pos >= length:
                return None

            marker = data[pos]
            pos += 1

            if marker == 0xD9:
                if not (has_sof0 and has_sos and pos == length):
                    return None
                kept_spans.append((seg_start, pos))
                if not stripped:
                    return data
                return b"".join(data[start:end] for start, end in kept_spans)
            if marker == 0x01:
                kept_spans.append((seg_start, pos))
                continue
            if marker == 0x00 or marker == 0xD8 or 0xD0 <= marker <= 0xD7:
                return None

            if pos + 2 > length:
                return None
            seg_len = (data[pos] << 8) | data[pos + 1]
            if seg_len < 2 or pos + seg_len > length:
                return None
            seg_end = pos + seg_len

            if marker == 0xC0:
                if has_sof0 or seg_len != 17:
                    return None
                precision = data[pos + 2]
                height = (data[pos + 3] << 8) | data[pos + 4]
                width = (data[pos + 5] << 8) | data[pos + 6]
                num_components = data[pos + 7]
                if precision != 8 or num_components != 3 or width <= 0 or height <= 0:
                    return None
                if expected_size is not None and (width, height) != expected_size:
                    return None
                component_ids = (data[pos + 8], data[pos + 11], data[pos + 14])
                if component_ids != cls._STANDARD_YCBCR_COMPONENT_IDS:
                    return None
                has_sof0 = True
                kept_spans.append((seg_start, seg_end))
                pos = seg_end
                continue

            if marker in cls._UNSUPPORTED_JPEG_MARKERS:
                return None

            if marker == 0xEE:
                payload = data[pos + 2 : seg_end]
                if payload.startswith(b"Adobe"):
                    if len(payload) < 12 or payload[11] != 1:
                        return None
                    kept_spans.append((seg_start, seg_end))
                else:
                    stripped = True
                pos = seg_end
                continue

            if marker == 0xE0:
                if data[pos + 2 : pos + 7] == b"JFXX\x00":
                    stripped = True
                else:
                    kept_spans.append((seg_start, seg_end))
                pos = seg_end
                continue

            if marker == 0xFE or (0xE1 <= marker <= 0xEF):
                stripped = True
                pos = seg_end
                continue

            if marker == 0xDA:
                if not has_sof0 or seg_len < 8:
                    return None
                num_scan_components = data[pos + 2]
                if num_scan_components < 1 or seg_len != 6 + 2 * num_scan_components:
                    return None
                has_sos = True
                pos = seg_end

                while True:
                    ff_pos = data.find(b"\xff", pos)
                    if ff_pos == -1 or ff_pos + 1 >= length:
                        return None
                    next_pos = ff_pos + 1
                    next_byte = data[next_pos]
                    if next_byte == 0x00 or 0xD0 <= next_byte <= 0xD7:
                        pos = next_pos + 1
                        continue
                    if next_byte == 0xFF:
                        while next_pos < length and data[next_pos] == 0xFF:
                            next_pos += 1
                        if next_pos >= length:
                            return None
                        next_byte = data[next_pos]
                        if next_byte == 0x00:
                            return None
                        if 0xD0 <= next_byte <= 0xD7:
                            pos = next_pos + 1
                            continue
                        pos = ff_pos
                        break
                    pos = ff_pos
                    break
                kept_spans.append((seg_start, pos))
                continue

            kept_spans.append((seg_start, seg_end))
            pos = seg_end

        return None

    @classmethod
    def _is_valid_baseline_rgb_jpeg_bytes(cls, data: bytes, expected_size=None) -> bool:
        """严格校验原始字节流是否为合法且完整的基线 8-bit 3 通道 YCbCr JPEG。"""
        return cls._sanitize_baseline_rgb_jpeg_bytes(data, expected_size=expected_size) is not None

    def _read_image_jpeg_payload(self, path):
        with Image.open(path) as img:
            if self._can_passthrough_jpeg_header(img):
                width, height = img.size
                with open(path, "rb") as raw_file:
                    raw_bytes = raw_file.read()
                sanitized_bytes = self._sanitize_baseline_rgb_jpeg_bytes(
                    raw_bytes, expected_size=(width, height)
                )
                if sanitized_bytes is not None:
                    return sanitized_bytes, width, height

            converted_img = self._prepare_rgb_image(img, copy_rgb=False)
            try:
                width, height = converted_img.size
                jpeg_buffer = io.BytesIO()
                converted_img.save(jpeg_buffer, format="JPEG")
                jpeg_bytes = jpeg_buffer.getvalue()
                jpeg_buffer.close()
                return jpeg_bytes, width, height
            finally:
                if converted_img is not img:
                    converted_img.close()

    @staticmethod
    def _write_pdf_page(pdf, page_ref, contents_ref, jpeg_bytes, width, height, resolution):
        image_ref = pdf.write_obj(
            None,
            stream=jpeg_bytes,
            Type=PdfParser.PdfName("XObject"),
            Subtype=PdfParser.PdfName("Image"),
            Width=width,
            Height=height,
            Filter=PdfParser.PdfName("DCTDecode"),
            BitsPerComponent=8,
            ColorSpace=PdfParser.PdfName("DeviceRGB"),
        )

        page_width = width * 72.0 / resolution
        page_height = height * 72.0 / resolution
        pdf.write_page(
            page_ref,
            Resources=PdfParser.PdfDict(
                ProcSet=[
                    PdfParser.PdfName("PDF"),
                    PdfParser.PdfName("ImageC"),
                ],
                XObject=PdfParser.PdfDict(image=image_ref),
            ),
            MediaBox=[0, 0, page_width, page_height],
            Contents=contents_ref,
        )

        page_contents = b"q %f 0 0 %f 0 0 cm /image Do Q\n" % (
            page_width,
            page_height,
        )
        pdf.write_obj(contents_ref, stream=page_contents)

    def _write_pdf_from_images(
        self,
        image_paths,
        output_file,
        *,
        on_log=None,
        log_before_finalize=False,
        resolution=100.0,
        max_workers=None,
        should_cancel=None,
    ):
        def log(msg):
            if on_log:
                on_log(msg)

        image_paths = list(image_paths)
        check_cancelled(should_cancel)

        output_dir = os.path.dirname(output_file)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir, exist_ok=True)

        workers = self._resolve_worker_count(len(image_paths), max_workers)

        with atomic_output(output_file, should_cancel=should_cancel) as stream:
            pdf = PdfParser.PdfParser(
                f=stream,
                filename=os.fspath(output_file),
                mode="wb",
            )
            try:
                now = time.gmtime()
                title = os.path.splitext(os.path.basename(output_file))[0]
                if title:
                    pdf.info["Title"] = title
                pdf.info["CreationDate"] = now
                pdf.info["ModDate"] = now

                pdf.start_writing()
                pdf.write_header()
                pdf.write_comment("created by Pillow PDF driver")

                page_refs = []
                contents_refs = []
                for _ in image_paths:
                    page_ref = pdf.next_object_id(0)
                    contents_ref = pdf.next_object_id(0)
                    page_refs.append(page_ref)
                    contents_refs.append(contents_ref)
                    pdf.pages.append(page_ref)

                pdf.write_catalog()

                if len(image_paths) <= 1 or workers <= 1:
                    for page_ref, contents_ref, path in zip(page_refs, contents_refs, image_paths):
                        check_cancelled(should_cancel)
                        log(f"处理图片: {os.path.basename(path)}")
                        jpeg_bytes, width, height = self._read_image_jpeg_payload(path)
                        check_cancelled(should_cancel)
                        self._write_pdf_page(
                            pdf,
                            page_ref,
                            contents_ref,
                            jpeg_bytes,
                            width,
                            height,
                            resolution,
                        )
                        jpeg_bytes = None
                else:
                    prefetch_limit = min(len(image_paths), workers * 2)

                    def _read_payload_cancellable(img_path):
                        check_cancelled(should_cancel)
                        return self._read_image_jpeg_payload(img_path)

                    with ThreadPoolExecutor(max_workers=workers) as executor:
                        pending = deque()
                        next_submit = 0
                        total = len(image_paths)
                        try:
                            while next_submit < prefetch_limit:
                                check_cancelled(should_cancel)
                                pending.append(
                                    executor.submit(
                                        _read_payload_cancellable,
                                        image_paths[next_submit],
                                    )
                                )
                                next_submit += 1

                            for page_ref, contents_ref, path in zip(
                                page_refs, contents_refs, image_paths
                            ):
                                check_cancelled(should_cancel)
                                log(f"处理图片: {os.path.basename(path)}")
                                future = pending.popleft()
                                jpeg_bytes, width, height = future.result()
                                del future
                                check_cancelled(should_cancel)
                                if next_submit < total:
                                    pending.append(
                                        executor.submit(
                                            _read_payload_cancellable,
                                            image_paths[next_submit],
                                        )
                                    )
                                    next_submit += 1
                                self._write_pdf_page(
                                    pdf,
                                    page_ref,
                                    contents_ref,
                                    jpeg_bytes,
                                    width,
                                    height,
                                    resolution,
                                )
                                jpeg_bytes = None
                        except BaseException:
                            for pending_future in pending:
                                pending_future.cancel()
                            pending.clear()
                            raise

                check_cancelled(should_cancel)
                if log_before_finalize:
                    log("正在生成 PDF 文件...")
                pdf.write_xref_and_trailer()
                stream.flush()
            finally:
                pdf.close()

    def _convert_merge(
        self,
        image_paths,
        output_file,
        on_log,
        on_finished,
        *,
        max_workers=None,
        should_cancel=None,
    ):
        def log(msg):
            if on_log:
                on_log(msg)

        def finished(ok, msg):
            if on_finished:
                on_finished(ok, msg)

        image_paths = list(image_paths)
        check_cancelled(should_cancel)
        log(f"正在准备合并 {len(image_paths)} 张图片...")

        self._write_pdf_from_images(
            image_paths,
            output_file,
            on_log=on_log,
            log_before_finalize=True,
            resolution=100.0,
            max_workers=max_workers,
            should_cancel=should_cancel,
        )

        log(f"成功生成: {os.path.basename(output_file)}")
        finished(True, output_file)

    def _convert_single(
        self,
        image_paths,
        output_dir,
        on_log,
        on_finished,
        *,
        max_workers=None,
        should_cancel=None,
    ):
        def log(msg):
            if on_log:
                on_log(msg)

        def finished(ok, msg):
            if on_finished:
                on_finished(ok, msg)

        image_paths = list(image_paths)
        check_cancelled(should_cancel)

        if not os.path.exists(output_dir):
            os.makedirs(output_dir, exist_ok=True)

        grouped_tasks: dict[str, list[tuple[int, object, str]]] = {}
        for idx, path in enumerate(image_paths):
            base_name = os.path.splitext(os.path.basename(path))[0]
            output_file = os.path.join(output_dir, f"{base_name}.pdf")
            group_key = os.path.normcase(os.path.abspath(output_file))
            grouped_tasks.setdefault(group_key, []).append((idx, path, output_file))

        workers = self._resolve_worker_count(len(image_paths), max_workers)
        effective_workers = min(workers, len(grouped_tasks))

        success_count = 0
        if len(image_paths) <= 1 or effective_workers <= 1:
            for path in image_paths:
                check_cancelled(should_cancel)
                base_name = os.path.splitext(os.path.basename(path))[0]
                output_file = os.path.join(output_dir, f"{base_name}.pdf")
                try:
                    self._write_pdf_from_images(
                        [path],
                        output_file,
                        on_log=on_log,
                        log_before_finalize=False,
                        resolution=100.0,
                        max_workers=1,
                        should_cancel=should_cancel,
                    )
                    success_count += 1
                except CancelledError:
                    raise
                except Exception as e:
                    log(f"转换 {os.path.basename(path)} 失败: {str(e)}")
        else:
            def _run_group(group_items):
                group_results = []
                for idx, path, output_file in group_items:
                    check_cancelled(should_cancel)
                    item_logs = []
                    try:
                        self._write_pdf_from_images(
                            [path],
                            output_file,
                            on_log=item_logs.append,
                            log_before_finalize=False,
                            resolution=100.0,
                            max_workers=1,
                            should_cancel=should_cancel,
                        )
                        group_results.append((idx, item_logs, True))
                    except CancelledError:
                        raise
                    except Exception as e:
                        item_logs.append(f"转换 {os.path.basename(path)} 失败: {str(e)}")
                        group_results.append((idx, item_logs, False))
                return group_results

            with ThreadPoolExecutor(max_workers=effective_workers) as executor:
                futures = []
                try:
                    for group_items in grouped_tasks.values():
                        check_cancelled(should_cancel)
                        futures.append(executor.submit(_run_group, group_items))

                    results_by_index = {}
                    next_log_index = 0
                    for future in as_completed(futures):
                        check_cancelled(should_cancel)
                        group_results = future.result()
                        for idx, item_logs, ok in group_results:
                            results_by_index[idx] = (item_logs, ok)
                        while next_log_index in results_by_index:
                            item_logs, ok = results_by_index.pop(next_log_index)
                            for msg in item_logs:
                                log(msg)
                            if ok:
                                success_count += 1
                            next_log_index += 1
                except BaseException:
                    for future in futures:
                        future.cancel()
                    raise

        check_cancelled(should_cancel)
        fail_count = len(image_paths) - success_count
        if success_count == 0:
            finished(False, f"所有文件转换失败（共 {len(image_paths)} 个）")
        elif fail_count > 0:
            log(f"完成转换: 成功 {success_count}/{len(image_paths)}")
            finished(False, f"成功 {success_count} 个，失败 {fail_count} 个")
        else:
            log(f"完成转换: 成功 {success_count}/{len(image_paths)}")
            finished(True, f"成功转换 {success_count} 个文件")
