import io
import os
import time

from PIL import Image, PdfParser

from core.utils.atomic_output import atomic_output


class ImageToPdfConverter:
    def convert(self, image_paths, output_path, merge=True, *, on_log=None, on_finished=None):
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

            if merge:
                self._convert_merge(image_paths, output_path, on_log, on_finished)
            else:
                self._convert_single(image_paths, output_path, on_log, on_finished)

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

    def _convert_merge(self, image_paths, output_file, on_log, on_finished):
        def log(msg):
            if on_log:
                on_log(msg)

        def finished(ok, msg):
            if on_finished:
                on_finished(ok, msg)

        log(f"正在准备合并 {len(image_paths)} 张图片...")

        # 确保输出目录存在
        output_dir = os.path.dirname(output_file)
        if output_dir and not os.path.exists(output_dir):
            os.makedirs(output_dir, exist_ok=True)

        resolution = 100.0
        with atomic_output(output_file) as stream:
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

                for page_ref, contents_ref, path in zip(page_refs, contents_refs, image_paths):
                    log(f"处理图片: {os.path.basename(path)}")
                    with Image.open(path) as img:
                        converted_img = self._prepare_rgb_image(img, copy_rgb=False)
                        try:
                            width, height = converted_img.size
                            jpeg_buffer = io.BytesIO()
                            converted_img.save(jpeg_buffer, format="JPEG")
                            jpeg_bytes = jpeg_buffer.getvalue()
                            jpeg_buffer.close()
                        finally:
                            if converted_img is not img:
                                converted_img.close()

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

                log("正在生成 PDF 文件...")
                pdf.write_xref_and_trailer()
                stream.flush()
            finally:
                pdf.close()

        log(f"成功生成: {os.path.basename(output_file)}")
        finished(True, output_file)

    def _convert_single(self, image_paths, output_dir, on_log, on_finished):
        def log(msg):
            if on_log:
                on_log(msg)

        def finished(ok, msg):
            if on_finished:
                on_finished(ok, msg)

        try:
            if not os.path.exists(output_dir):
                os.makedirs(output_dir)

            success_count = 0
            for path in image_paths:
                try:
                    log(f"处理图片: {os.path.basename(path)}")
                    with Image.open(path) as img:
                        converted_img = self._prepare_rgb_image(img, copy_rgb=False)

                        base_name = os.path.splitext(os.path.basename(path))[0]
                        output_file = os.path.join(output_dir, f"{base_name}.pdf")
                        
                        try:
                            converted_img.save(output_file, "PDF", resolution=100.0)
                        finally:
                            if converted_img is not img:
                                converted_img.close()
                        success_count += 1
                    
                except Exception as e:
                    log(f"转换 {os.path.basename(path)} 失败: {str(e)}")

            fail_count = len(image_paths) - success_count
            if success_count == 0:
                finished(False, f"所有文件转换失败（共 {len(image_paths)} 个）")
            elif fail_count > 0:
                log(f"完成转换: 成功 {success_count}/{len(image_paths)}")
                finished(False, f"成功 {success_count} 个，失败 {fail_count} 个")
            else:
                log(f"完成转换: 成功 {success_count}/{len(image_paths)}")
                finished(True, f"成功转换 {success_count} 个文件")

        except Exception as e:
            raise e
